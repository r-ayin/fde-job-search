"""全国全行业通用北森（zhiye.com）企业官网招聘采集器（纯标准库 + 完整分页循环）。"""

import json
import re
import time
import urllib.request
from typing import Any, Dict, List, Optional

from ..china_cities import matches_target_cities
from ..models import JobPosting, normalize_job

API_PATH = "/api/Jobad/GetJobAdPageList"
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "X-Requested-With": "xmlhttprequest",
    "langType": "zh_CN",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
}


def strip_html(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>|</p\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
    text = re.sub(r"[ \t\u3000]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def fetch_beisen_pages(org: str, category: Optional[str] = "1",
                       page_size: int = 200, max_pages: int = 20) -> List[Dict[str, Any]]:
    """完整分页抓取北森门户全部岗位（修复旧版单页 PageIndex=0 静默截断问题）。"""
    url = f"https://{org}.zhiye.com{API_PATH}"
    all_items: List[Dict[str, Any]] = []
    seen_ids = set()
    for page_index in range(max_pages):
        body: Dict[str, Any] = {
            "PageIndex": page_index,
            "PageSize": page_size,
            "DisplayFields": ["LocId", "Category"],
        }
        if category:
            body["Category"] = [str(category)]
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=HEADERS, method="POST")
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if data.get("Code") != 200:
            raise RuntimeError(f"北森接口异常 Code={data.get('Code')} Message={data.get('Message')}")
        chunk = data.get("Data") or []
        if not chunk:
            break
        added = 0
        for item in chunk:
            jid = item.get("JobAdId")
            if jid in seen_ids:
                continue
            seen_ids.add(jid)
            all_items.append(item)
            added += 1
        if len(chunk) < page_size or added == 0:
            break
        time.sleep(0.3)
    return all_items


def collect_beisen_companies(sites: List[Dict[str, Any]], target_cities: Optional[List[str]] = None,
                             title_keywords: Optional[List[str]] = None,
                             exclude_keywords: Optional[List[str]] = None,
                             allow_remote: bool = True, category: Optional[str] = "1",
                             debug: bool = False) -> List[JobPosting]:
    """按配置企业池、全国目标城市与任意岗位关键词批量抓取北森官网岗位。"""
    results: List[JobPosting] = []
    kws = [k.lower() for k in (title_keywords or []) if k]
    excl = [k.lower() for k in (exclude_keywords or []) if k]

    for entry in sites:
        org = entry.get("org")
        company = entry.get("company") or org
        if not org:
            continue
        try:
            items = fetch_beisen_pages(org, category=entry.get("category", category))
        except Exception as e:
            if debug:
                print(f"[beisen] {company} ({org}) 抓取失败: {e}", flush=True)
            continue

        matched_count = 0
        for item in items:
            title = str(item.get("JobAdName") or "")
            tl = title.lower()
            if excl and any(e in tl for e in excl):
                continue
            if kws and not any(k in tl for k in kws):
                continue
            locs = [str(x) for x in (item.get("LocNames") or []) if x]
            if not matches_target_cities(locs, target_cities, allow_remote=allow_remote):
                continue
            duty = strip_html(item.get("Duty") or "")
            require = strip_html(item.get("Require") or "")
            jd = (duty + ("\n\n【任职要求】\n" + require if require else "")).strip()
            if not jd:
                continue
            matched_count += 1
            pub = ""
            m = re.match(r"(\d{4}-\d{2}-\d{2})", str(item.get("ChangeDate") or ""))
            if m:
                pub = m.group(1)
            results.append(normalize_job({
                "uid": f"beisen:{org}:{item.get('JobAdId')}",
                "source": "beisen",
                "company": company,
                "title": title,
                "jd": jd,
                "locations": locs,
                "published_at": pub,
                "url": f"https://{org}.zhiye.com/social/jobs?id={item.get('JobAdId')}",
            }))
        if debug:
            print(f"[beisen] {company} ({org}): 总 {len(items)} 条 / 命中 {matched_count} 条", flush=True)
    return results
