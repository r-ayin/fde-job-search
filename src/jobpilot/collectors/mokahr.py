"""全国全行业通用 MokaHR 企业官网招聘采集器（城市、岗位词与企业池完全参数化）。"""

import base64
import html
import json
import re
import time
import urllib.request
from typing import Any, Dict, List, Optional

from ..china_cities import matches_target_cities
from ..models import JobPosting, normalize_job

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


def _decrypt_aes_cbc(b64: str, key: str, iv: str) -> Dict[str, Any]:
    try:
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import unpad
    except ImportError as e:
        raise RuntimeError("抓取 MokaHR 加密接口需要安装 pycryptodome：`pip install pycryptodome`") from e
    ct = base64.b64decode(b64)
    cipher = AES.new(key.encode("utf-8"), AES.MODE_CBC, iv.encode("utf-8"))
    return json.loads(unpad(cipher.decrypt(ct), AES.block_size).decode("utf-8"))


def strip_html(s: str) -> str:
    if not s:
        return ""
    t = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", s, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


class MokaClient:
    def __init__(self, org: str, site_id: str, site_type: str = "social"):
        self.org = org
        self.site_id = str(site_id)
        self.site_type = site_type
        self.base = f"https://app.mokahr.com/{site_type}-recruitment/{org}/{site_id}"
        self.iv: Optional[str] = None

    def load(self) -> bool:
        req = urllib.request.Request(self.base, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", errors="ignore")
        m = re.search(r'id="init-data"[^>]*value="([^"]*)"', body)
        if m:
            try:
                self.iv = json.loads(html.unescape(m.group(1))).get("aesIv")
            except Exception:
                pass
        return bool(self.iv)

    def _post(self, path: str, body: Dict[str, Any]):
        req = urllib.request.Request(
            f"https://app.mokahr.com/api/outer/ats-apply/website/{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"User-Agent": UA, "Referer": self.base, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8", errors="ignore"))
        if not d.get("necromancer") or not d.get("data") or not self.iv:
            return None
        return _decrypt_aes_cbc(d["data"], d["necromancer"], self.iv)

    def list_jobs(self, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        dec = self._post("jobs", {
            "orgId": self.org, "siteId": self.site_id, "limit": limit, "offset": offset,
            "needStat": True, "site": self.site_type,
        })
        if not dec:
            return []
        inner = dec.get("data") if isinstance(dec.get("data"), dict) else dec
        return (inner or {}).get("jobs") or []

    def detail(self, job_id: Any):
        dec = self._post("job", {"orgId": self.org, "siteId": self.site_id, "jobId": job_id, "site": self.site_type})
        if not dec:
            return None
        return dec.get("data") if isinstance(dec.get("data"), dict) else dec

    def collect_all(self, cap: int = 1500) -> List[Dict[str, Any]]:
        seen, out, off = set(), [], 0
        while off < cap:
            js = self.list_jobs(limit=50, offset=off)
            if not js:
                break
            for j in js:
                jid = j.get("id")
                if jid in seen:
                    continue
                seen.add(jid)
                out.append(j)
            if len(js) < 50:
                break
            off += 50
            time.sleep(0.35)
        return out


def collect_moka_companies(sites: List[Dict[str, Any]], target_cities: Optional[List[str]] = None,
                           title_keywords: Optional[List[str]] = None,
                           exclude_keywords: Optional[List[str]] = None,
                           allow_remote: bool = True, jd_limit: int = 30) -> List[JobPosting]:
    """按配置企业池、全国目标城市与任意岗位关键词批量抓取 MokaHR 官网岗位。"""
    results: List[JobPosting] = []
    kws = [k.lower() for k in (title_keywords or []) if k]
    excl = [k.lower() for k in (exclude_keywords or []) if k]

    for entry in sites:
        comp = entry.get("company") or entry.get("org")
        org = entry.get("org")
        sid = entry.get("site_id")
        if not org or not sid:
            continue
        client = MokaClient(org, str(sid), site_type=entry.get("site_type") or "social")
        if not client.load():
            continue
        jobs = client.collect_all(cap=int(entry.get("cap") or 1000))
        picked = []
        for j in jobs:
            title = str(j.get("title") or "")
            tl = title.lower()
            if excl and any(e in tl for e in excl):
                continue
            if kws and not any(k in tl for k in kws):
                continue
            locs = [
                f"{l.get('provinceName') or ''}{l.get('cityName') or ''}"
                for l in (j.get("locations") or [])
                if isinstance(l, dict)
            ]
            if not matches_target_cities(locs, target_cities, allow_remote=allow_remote):
                continue
            picked.append((j, [l.get("cityName") or "" for l in (j.get("locations") or []) if l.get("cityName")]))

        for j, locs in picked[:jd_limit]:
            d = client.detail(j["id"])
            if not d:
                continue
            jd = strip_html(d.get("jobDescription") or "")
            results.append(normalize_job({
                "uid": f"moka:{org}:{j.get('id')}",
                "source": "mokahr",
                "company": comp,
                "title": d.get("title") or j.get("title"),
                "jd": jd,
                "locations": locs,
                "employment_type": d.get("commitment") or j.get("commitment") or "社招",
                "published_at": str(j.get("publishedAt") or "")[:10],
                "url": f"{client.base}#/job/{j.get('id')}",
            }))
            time.sleep(0.5)
    return results
