"""统一数据模型与多源岗位 Schema 归一化（消灭 company vs brand / jd vs desc 断裂）。"""

from dataclasses import asdict, dataclass, field
import re
from typing import Any, Dict, List, Optional, Tuple


# 薪资正则：支持 15-25K、15-25k·14薪、8000-12000元/月、200-300元/天、30-50万/年、1.5-2.5万
_RE_K = re.compile(r"(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*[kK千](?:[·*×](\d+)薪)?")
_RE_W_YEAR = re.compile(r"(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*万\s*/?\s*年")
_RE_W_MONTH = re.compile(r"(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*万\s*/?\s*月")
_RE_W_BARE = re.compile(r"(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*万(?![/年])")
_RE_YUAN_DAY = re.compile(r"(\d{2,5})\s*[-~至到]\s*(\d{2,5})\s*元\s*/?\s*[天日]")
_RE_YUAN_MONTH = re.compile(r"(\d{4,6})\s*[-~至到]\s*(\d{4,6})\s*(?:元)?(?:\s*/?\s*月)?(?!\s*/?\s*[天日])")
_RE_JOB_SALARY_TAIL = re.compile(
    r"\s*(\d+(?:\.\d+)?\s*[-~]\s*\d+(?:\.\d+)?\s*[Kk千](?:[·*×]\d+薪)?|"
    r"\d+\s*[-~]\s*\d+\s*元/?[天月]?|面议)\s*$"
)


def clean_job_title(title: str) -> str:
    """剥离岗位标题尾部附带的薪资串，避免写进打招呼文案。"""
    if not title:
        return ""
    return _RE_JOB_SALARY_TAIL.sub("", str(title)).strip()


def parse_salary_monthly_k(salary_text: str) -> Tuple[Optional[float], Optional[float]]:
    """把各行业/各平台薪资文本统一换算为月薪区间 (min_k, max_k)，单位：千元/月。

    支持：
      - '15-25K' / '18-30k·14薪' → (15.0, 25.0) / (18.0, 30.0)
      - '30-48万/年' → (25.0, 40.0)
      - '1.5-2.5万/月' → (15.0, 25.0)
      - '8000-12000元/月' → (8.0, 12.0)
      - '200-300元/天' → (4.4, 6.6)（按 22 工作日估算）
      - '面议' / 空 → (None, None)
    """
    s = str(salary_text or "").strip()
    if not s or "面议" in s:
        return None, None
    m = _RE_K.search(s)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = _RE_W_YEAR.search(s)
    if m:
        return round(float(m.group(1)) * 10.0 / 12.0, 2), round(float(m.group(2)) * 10.0 / 12.0, 2)
    m = _RE_W_MONTH.search(s)
    if m:
        return round(float(m.group(1)) * 10.0, 2), round(float(m.group(2)) * 10.0, 2)
    m = _RE_W_BARE.search(s)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        # 无后缀「万」：>=10 视为年薪（如 30-50万），<10 视为月薪（如 1.5-2.5万）
        if lo >= 10.0:
            return round(lo * 10.0 / 12.0, 2), round(hi * 10.0 / 12.0, 2)
        return round(lo * 10.0, 2), round(hi * 10.0, 2)
    m = _RE_YUAN_DAY.search(s)
    if m:
        return round(float(m.group(1)) * 22.0 / 1000.0, 2), round(float(m.group(2)) * 22.0 / 1000.0, 2)
    m = _RE_YUAN_MONTH.search(s)
    if m:
        return round(float(m.group(1)) / 1000.0, 2), round(float(m.group(2)) / 1000.0, 2)
    return None, None


@dataclass
class JobPosting:
    """全渠道统一岗位数据模型（兼容 BOSS / MokaHR / 北森 / 自定义官网 / 图片 JD）。"""
    uid: str
    title: str
    company: str
    source: str = "custom"
    url: str = ""
    eid: str = ""
    hr: str = ""
    salary: str = ""
    salary_min_k: Optional[float] = None
    salary_max_k: Optional[float] = None
    locations: List[str] = field(default_factory=list)
    experience: str = ""
    education: str = ""
    employment_type: str = "社招"
    tags: List[str] = field(default_factory=list)
    jd: str = ""
    published_at: str = ""
    status: str = "collected"  # collected | scored | drafted | approved | sent | skipped
    match_score: Optional[float] = None
    match_grade: str = ""
    match_report: Optional[Dict[str, Any]] = None
    draft_message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_job(raw: Dict[str, Any]) -> JobPosting:
    """将任意来源（含历史 BOSS/Moka/北森/自定义 JSON）归一化为统一 JobPosting。"""
    if not isinstance(raw, dict):
        raise ValueError("岗位记录必须是 JSON 对象")

    title = clean_job_title(
        raw.get("title") or raw.get("jobName") or raw.get("listName") or raw.get("JobAdName") or ""
    )
    company = str(
        raw.get("company") or raw.get("brand") or raw.get("brandName") or raw.get("listBrand") or ""
    ).strip()
    eid = str(raw.get("eid") or "").strip()
    source = str(raw.get("source") or ("boss" if eid else "custom")).strip()
    uid = str(raw.get("uid") or (f"boss:{eid}" if eid else "")).strip()
    if not uid:
        slug = re.sub(r"\W+", "_", f"{company}_{title}")[:64].strip("_")
        uid = f"{source}:{slug or 'unknown'}"

    jd = str(raw.get("jd") or raw.get("desc") or raw.get("description") or "").strip()
    salary = str(raw.get("salary") or raw.get("listSalary") or "").strip()
    smin, smax = parse_salary_monthly_k(salary)

    locs = raw.get("locations")
    if isinstance(locs, str):
        locs = [x.strip() for x in re.split(r"[,，;/、\s]+", locs) if x.strip()]
    elif not isinstance(locs, list):
        single = str(raw.get("location") or raw.get("city") or raw.get("area") or "").strip()
        locs = [single] if single else []
    else:
        locs = [str(x).strip() for x in locs if str(x).strip()]

    tags = raw.get("tags") or raw.get("listTags") or []
    if isinstance(tags, str):
        tags = [x.strip() for x in re.split(r"[,，;/、\s]+", tags) if x.strip()]
    else:
        tags = [str(x).strip() for x in tags if str(x).strip()]

    url = str(raw.get("url") or "").strip()
    if not url and eid:
        url = f"https://www.zhipin.com/job_detail/{eid}.html"

    return JobPosting(
        uid=uid,
        title=title or "未命名岗位",
        company=company or "未知公司",
        source=source,
        url=url,
        eid=eid,
        hr=str(raw.get("hr") or "").strip(),
        salary=salary,
        salary_min_k=raw.get("salary_min_k") if raw.get("salary_min_k") is not None else smin,
        salary_max_k=raw.get("salary_max_k") if raw.get("salary_max_k") is not None else smax,
        locations=locs,
        experience=str(raw.get("experience") or raw.get("expEdu") or "").strip(),
        education=str(raw.get("education") or "").strip(),
        employment_type=str(raw.get("employment_type") or raw.get("commitment") or "社招").strip(),
        tags=tags,
        jd=jd,
        published_at=str(raw.get("published_at") or raw.get("publishedAt") or "").strip(),
        status=str(raw.get("status") or "collected"),
        match_score=raw.get("match_score"),
        match_grade=str(raw.get("match_grade") or ""),
        match_report=raw.get("match_report") if isinstance(raw.get("match_report"), dict) else None,
        draft_message=str(raw.get("draft_message") or ""),
    )


@dataclass
class CandidateProfile:
    """全国、全行业通用求职者画像（替代所有硬编码岗位/城市/经历/黑名单）。"""
    name: str = ""
    target_cities: List[str] = field(default_factory=lambda: ["全国"])
    allow_remote: bool = True
    target_roles: List[str] = field(default_factory=list)
    role_synonyms: List[str] = field(default_factory=list)
    industries: List[str] = field(default_factory=list)
    skills: List[str] = field(default_factory=list)
    avoid_keywords: List[str] = field(default_factory=list)
    exclude_title_keywords: List[str] = field(default_factory=list)
    exclude_companies: List[str] = field(default_factory=list)
    salary_min_k: Optional[float] = None
    salary_target_k: Optional[float] = None
    years_experience: Optional[float] = None
    education: str = ""
    highlights: List[str] = field(default_factory=list)
    resume_summary: str = ""
    resume_url: str = ""
    willing_to_travel: bool = True
    outreach_tone: str = "专业简洁、突出与岗位的真实契合点"
    outreach_disclosure: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CandidateProfile":
        if not isinstance(data, dict):
            return cls()
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
