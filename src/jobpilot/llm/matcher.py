"""全国全行业通用两阶段岗位匹配评分引擎。

Stage 1（规则快筛与可解释基线，零成本）：
  - 城市/多城/全国/远程匹配；
  - 候选人自定义公司黑名单 & 排除标题词（彻底去除阿里/FDE 硬编码）；
  - 词边界 + 否定语境感知关键词匹配（彻底解决 `react` 误杀 `ReAct Agent`、`java` 误杀 `JavaScript`、`不要求 K8s` 误扣分）；
  - 全行业薪资评估（高于期望不扣分反加分！）。

Stage 2（LLM 语义深度评分，自动走 resolver 匹配的模型）：
  - 结合完整 CandidateProfile + JD 正文输出严格 JSON（score / grade / matched_evidence / gaps / summary）；
  - 无可用模型时自动优雅降级至 Stage 1 规则评分。
"""

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..china_cities import matches_target_cities
from ..models import CandidateProfile, JobPosting
from . import resolver

_NEGATION_WINDOW_RE = re.compile(r"(?:不要求|无需|不需要|非必须|不涉及|不用|不限|无须|excluding|no\s+need\s+for)\s*$", re.I)
_REACT_AGENT_RE = re.compile(r"\breact\s*(?:agent|框架|范式|推理|模式|loop|prompt)", re.I)


def _find_keyword_matches(keyword: str, text: str) -> List[re.Match]:
    """区分英文词边界与中英混排可选空白，避免 java 误命中 javascript 且兼容 'AI应用' vs 'AI 应用'。"""
    kw = (keyword or "").strip()
    if not kw or not text:
        return []
    if re.fullmatch(r"[A-Za-z0-9_+#.\-]+", kw):
        # 纯英文/技术词加词边界（避免前后紧贴字母或数字）
        pat = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(kw) + r"(?![A-Za-z0-9_])", re.I)
    else:
        # 中英混排允许中英文边界处存在可选空白（如「AI应用工程师」匹配「AI 应用工程师」）
        tokens = re.findall(r"[A-Za-z0-9_+#.\-]+|[\u4e00-\u9fff]+|[^\sA-Za-z0-9\u4e00-\u9fff]+", kw)
        expr = r"\s*".join(re.escape(tok) for tok in tokens if tok)
        pat = re.compile(expr, re.I)
    return list(pat.finditer(text))


def keyword_present_positive(keyword: str, text: str) -> bool:
    """判断关键词是否在文本中被**肯定性**提及（排除否定语境及 ReAct Agent 歧义）。"""
    kw_low = (keyword or "").strip().lower()
    for m in _find_keyword_matches(keyword, text):
        start = m.start()
        prefix = text[max(0, start - 14):start]
        if _NEGATION_WINDOW_RE.search(prefix):
            continue
        # 特例消歧：候选人回避前端 React 时，不把 LLM 的 ReAct Agent 误判为前端 React
        if kw_low == "react":
            window = text[max(0, start - 4):min(len(text), m.end() + 14)]
            if _REACT_AGENT_RE.search(window):
                continue
        return True
    return False


def _grade(score: float) -> str:
    if score >= 80:
        return "S"
    if score >= 65:
        return "A"
    if score >= 50:
        return "B"
    if score >= 35:
        return "C"
    return "Skip"


def rule_score_job(job: JobPosting, profile: CandidateProfile) -> Dict[str, Any]:
    """Stage 1 通用规则评分（0–100 分，支持任意城市/任意行业岗位）。"""
    title = job.title or ""
    jd = job.jd or ""
    company = job.company or ""
    blob = f"{title}\n{jd}\n{' '.join(job.tags)}"

    evidence: List[str] = []
    gaps: List[str] = []

    # 1. 硬门槛：公司黑名单 / 排除标题词 / 城市不符
    for bad_comp in profile.exclude_companies:
        if bad_comp and bad_comp.lower() in company.lower():
            return {
                "score": 0, "grade": "Skip", "engine": "rule",
                "matched_evidence": [], "gaps": [f"命中排除公司: {bad_comp}"],
                "summary": f"跳过（命中排除公司 {bad_comp}）",
            }
    for bad_title in profile.exclude_title_keywords:
        if bad_title and keyword_present_positive(bad_title, title):
            return {
                "score": 5, "grade": "Skip", "engine": "rule",
                "matched_evidence": [], "gaps": [f"标题命中排除词: {bad_title}"],
                "summary": f"跳过（岗位方向不符：{bad_title}）",
            }

    score = 0.0

    # 2. 城市与远程匹配（15分）
    if matches_target_cities(job.locations, profile.target_cities, profile.allow_remote, jd):
        score += 15
        loc_txt = "/".join(job.locations) if job.locations else "未限地点"
        evidence.append(f"地点符合（{loc_txt}）")
    else:
        gaps.append(f"地点不在目标城市（岗位: {'/'.join(job.locations) or '未知'}）")
        return {
            "score": 10, "grade": "Skip", "engine": "rule",
            "matched_evidence": [], "gaps": gaps, "summary": "跳过（城市不匹配）",
        }

    # 3. 目标岗位方向（30分）
    primary_roles = [r for r in profile.target_roles if r]
    synonym_roles = [r for r in profile.role_synonyms if r]
    if not primary_roles and not synonym_roles:
        score += 20
        evidence.append("未限定岗位名（全岗位放行）")
    else:
        hit_primary = [r for r in primary_roles if keyword_present_positive(r, title)]
        hit_syn = [r for r in synonym_roles if keyword_present_positive(r, title)]
        hit_jd = [r for r in primary_roles + synonym_roles if keyword_present_positive(r, jd)]
        if hit_primary:
            score += 30
            evidence.append(f"核心目标岗位命中: {', '.join(hit_primary[:3])}")
        elif hit_syn:
            score += 24
            evidence.append(f"相关岗位命中: {', '.join(hit_syn[:3])}")
        elif hit_jd:
            score += 16
            evidence.append(f"JD 职责涉及目标方向: {', '.join(hit_jd[:3])}")
        else:
            score += 6
            gaps.append("标题与正文均未直接命中目标岗位词")

    # 4. 技能与能力匹配（30分）
    skills = [s for s in profile.skills if s]
    if skills:
        matched_skills = [s for s in skills if keyword_present_positive(s, blob)]
        ratio = len(matched_skills) / max(1, min(len(skills), 6))
        pts = min(30.0, round(ratio * 30.0, 1))
        score += pts
        if matched_skills:
            evidence.append(f"核心技能命中({len(matched_skills)}): {', '.join(matched_skills[:6])}")
        else:
            gaps.append("未命中画像核心技能关键词")
    else:
        score += 15

    # 5. 行业加分（10分）
    if profile.industries:
        ind_hits = [ind for ind in profile.industries if keyword_present_positive(ind, blob + " " + company)]
        if ind_hits:
            score += 10
            evidence.append(f"偏好行业命中: {', '.join(ind_hits[:3])}")
    else:
        score += 5

    # 6. 薪资评估（15分；高薪绝不扣分！）
    if profile.salary_min_k is not None and (job.salary_min_k is not None or job.salary_max_k is not None):
        lo = job.salary_min_k or 0.0
        hi = job.salary_max_k or lo
        target = profile.salary_target_k or profile.salary_min_k
        if hi < profile.salary_min_k:
            score += 2
            gaps.append(f"薪资低于底线（{job.salary} < {profile.salary_min_k}K）")
        elif lo >= target or hi >= target:
            score += 15
            evidence.append(f"薪资达标（{job.salary}）")
        else:
            score += 10
            evidence.append(f"薪资接近预期（{job.salary}）")
    else:
        score += 8

    # 7. 回避/短板扣分（严格走否定语境 + 词边界消歧）
    avoid_hits = [w for w in profile.avoid_keywords if keyword_present_positive(w, blob)]
    if avoid_hits:
        penalty = min(30.0, len(avoid_hits) * 8.0)
        score -= penalty
        gaps.append(f"涉及短板/回避要求: {', '.join(avoid_hits[:4])}")

    final_score = max(0, min(100, int(round(score))))
    grade = _grade(final_score)
    summary = f"{grade}级（{final_score}分）：" + ("；".join(evidence[:2]) if evidence else "匹配度一般")
    return {
        "score": final_score,
        "grade": grade,
        "engine": "rule",
        "matched_evidence": evidence,
        "gaps": gaps,
        "summary": summary,
    }


LLM_MATCH_PROMPT = """你是全国全行业通用的资深职业顾问与岗位匹配评估器。
请基于【候选人画像】和【目标岗位】，进行客观、证据驱动的匹配评分，严格只输出一个 JSON 对象（不要 markdown 代码块）：
{
  "score": 0-100整数,
  "grade": "S|A|B|C|Skip",
  "matched_evidence": ["最多4条具体匹配依据，引用JD与候选人真实技能/经历"],
  "gaps": ["最多3条真实差距或风险；若JD明确说不要求某项则绝不列为差距"],
  "summary": "一句话结论与投递建议"
}
规则：
1. 仅依据给定文本评估，禁止编造候选人未提及的经历；
2. 准确区分语境（例如「不要求 Java」不是差距，「ReAct Agent」不是前端 React）；
3. 若城市硬性不符且非远程、或命中公司黑名单，score <= 20 且 grade="Skip"。

【候选人画像】
%s

【目标岗位】
%s"""


def score_job(job: JobPosting, profile: CandidateProfile, use_llm: bool = True,
              candidates: Optional[List[Dict[str, Any]]] = None,
              caller: Optional[Callable] = None) -> Dict[str, Any]:
    """统一匹配入口：Stage 1 硬过滤/规则快筛 → Stage 2 LLM 语义评分（不可用时自动降级规则分）。"""
    base = rule_score_job(job, profile)
    if base["grade"] == "Skip" and base["score"] <= 10:
        return base
    if not use_llm:
        return base

    cands = candidates if candidates is not None else resolver.get_active_candidates("analysis")
    if not cands:
        return base

    prof_brief = json.dumps({
        "target_cities": profile.target_cities,
        "allow_remote": profile.allow_remote,
        "target_roles": profile.target_roles,
        "industries": profile.industries,
        "skills": profile.skills,
        "avoid_keywords": profile.avoid_keywords,
        "salary_min_k": profile.salary_min_k,
        "salary_target_k": profile.salary_target_k,
        "years_experience": profile.years_experience,
        "highlights": profile.highlights[:5],
        "resume_summary": profile.resume_summary[:400],
    }, ensure_ascii=False)
    job_brief = json.dumps({
        "company": job.company,
        "title": job.title,
        "salary": job.salary,
        "locations": job.locations,
        "experience": job.experience,
        "tags": job.tags[:10],
        "jd": (job.jd or "")[:1800],
    }, ensure_ascii=False)

    prompt = LLM_MATCH_PROMPT % (prof_brief, job_brief)
    fn = caller or resolver.call_model
    for cand in cands:
        try:
            res = fn(cand, prompt, images=None, temperature=0.1, max_tokens=500, timeout=30)
            obj = resolver.extract_json_obj(res["text"])
            sc = max(0, min(100, int(round(float(obj.get("score", base["score"]))))))
            grade = obj.get("grade") if obj.get("grade") in ("S", "A", "B", "C", "Skip") else _grade(sc)
            return {
                "score": sc,
                "grade": grade,
                "engine": f"llm:{res.get('model') or cand['model']}@{cand['name']}",
                "matched_evidence": [str(x)[:80] for x in (obj.get("matched_evidence") or [])][:4],
                "gaps": [str(x)[:80] for x in (obj.get("gaps") or [])][:3],
                "summary": str(obj.get("summary") or "")[:180],
                "rule_score": base["score"],
            }
        except Exception:
            continue
    return base
