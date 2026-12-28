"""全国通用 BOSS 直聘低频 CDP 采集器（城市码参数化 + PUA 薪资解码 + Fail-Closed 熔断）。"""

import json
import random
import time
import urllib.parse
from typing import List, Optional

from ..browser.dom import decode_pua_salary, read_job_cards, scroll_to_bottom
from ..browser.pacing import Pacing, RiskCircuitBreaker, is_risk_signal
from ..china_cities import boss_city_code
from ..models import JobPosting, normalize_job, parse_salary_monthly_k

DETAIL_EXTRACT_JS = r"""
(() => {
  const g = s => document.querySelector(s);
  const txt = el => el ? (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim() : '';
  const body = (document.body.innerText || '');
  let comp = '';
  const m = (document.title || '').match(/_([^_]+?)招聘-BOSS直聘/);
  if (m) comp = m[1].trim();
  if (!comp) comp = txt(g('.sider-company .name') || g('.company-name'));
  return JSON.stringify({
    url: location.href,
    bodyHead: body.slice(0, 500),
    ok: !!g('.job-sec-text'),
    title: txt(g('.name h1') || g('h1')),
    salaryRaw: txt(g('.salary')),
    company: comp,
    jd: txt(g('.job-sec-text')),
    tags: [...document.querySelectorAll('.job-keyword-list li')].map(e => txt(e)).filter(Boolean),
    expEdu: txt(g('.job-primary .text') || g('.info-primary p'))
  });
})()
"""


def build_boss_search_url(keyword: str, city: str = "全国") -> str:
    code = boss_city_code(city)
    q = urllib.parse.quote(str(keyword or "").strip())
    return f"https://www.zhipin.com/web/geek/job?query={q}&city={code}"


def search_jobs_via_cdp(cdp, keyword: str, city: str = "全国", scroll_rounds: int = 5,
                        pacing: Optional[Pacing] = None) -> List[JobPosting]:
    """在已登录标签页导航搜索关键词与全国任意城市，零额外接口调用读取 DOM 岗位卡。"""
    pace = pacing or Pacing()
    if pace.tripped:
        raise RiskCircuitBreaker(f"当前处于熔断状态（{pace.tripped}），禁止继续采集")
    url = build_boss_search_url(keyword, city)
    cdp.send("Page.navigate", {"url": url})
    time.sleep(3.0)
    body_head = cdp.val("(document.body.innerText || '').slice(0, 500)") or ""
    cur_url = cdp.val("location.href") or ""
    risk = is_risk_signal(cur_url, body_head)
    if risk:
        pace.trip(f"搜索页触发风控信号: {risk}")
        raise RiskCircuitBreaker(f"搜索页触发风控信号: {risk}")

    scroll_to_bottom(cdp, rounds=scroll_rounds, wait=1.3)
    data = read_job_cards(cdp) or {}
    out = []
    for c in data.get("cards") or []:
        out.append(normalize_job({
            "source": "boss",
            "eid": c.get("eid"),
            "title": c.get("title"),
            "company": c.get("company"),
            "salary": c.get("salary"),
            "locations": [c.get("location")] if c.get("location") else ([city] if city != "全国" else []),
            "tags": c.get("tags") or [],
        }))
    return out


def fetch_details_paced(cdp, jobs: List[JobPosting], pacing: Optional[Pacing] = None,
                        limit: int = 10, min_gap: float = 15.0, max_gap: float = 25.0) -> List[JobPosting]:
    """低频真实导航补全 JD 正文：仅成功页扣配额、解码 PUA 薪资、遇风控立即熔断。"""
    pace = pacing or Pacing(batch_cap=limit, daily_cap=30)
    allow = pace.check_before_round(limit)
    todo = [j for j in jobs if j.eid and not j.jd][:allow]
    updated: List[JobPosting] = []

    for idx, job in enumerate(todo):
        cdp.send("Page.navigate", {"url": f"https://www.zhipin.com/job_detail/{job.eid}.html"})
        d = {}
        for _ in range(14):
            time.sleep(1.2)
            raw = cdp.val(DETAIL_EXTRACT_JS)
            if not raw:
                continue
            try:
                d = json.loads(raw)
            except Exception:
                continue
            if d.get("ok") and job.eid in (d.get("url") or "") and d.get("title"):
                break

        risk = is_risk_signal(d.get("url"), d.get("bodyHead"))
        if risk:
            pace.trip(f"详情抓取命中风控信号: {risk}")
            raise RiskCircuitBreaker(f"详情抓取命中风控信号: {risk}")

        if d.get("ok") and d.get("jd"):
            job.jd = d["jd"]
            if d.get("title"):
                job.title = d["title"]
            if d.get("company"):
                job.company = d["company"]
            if d.get("salaryRaw"):
                job.salary = decode_pua_salary(d["salaryRaw"])
                job.salary_min_k, job.salary_max_k = parse_salary_monthly_k(job.salary)
            if d.get("tags"):
                job.tags = d["tags"]
            if d.get("expEdu"):
                job.experience = d["expEdu"]
            pace.record_success()  # 仅真正成功才扣减每日配额
            updated.append(job)

        if idx < len(todo) - 1:
            time.sleep(random.uniform(min_gap, max_gap))
    return updated
