"""事实受控、去同质化的求职打招呼文案生成器。

红线：
  1. 彻底清除硬编码个人经历与 `https://example.com/resume/` 占位符；
  2. 所有经历亮点严格来自 CandidateProfile.highlights / resume_summary，严禁 LLM 编造；
  3. 生成后立即经过 config.validate_outreach_message() 占位符与长度硬校验。
"""

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..config import validate_outreach_message
from ..models import CandidateProfile, JobPosting, clean_job_title
from . import resolver

DRAFT_PROMPT = """你是专业求职沟通助手。请根据【候选人真实画像】和【目标岗位】，撰写一段真诚、简洁、差异化的打招呼消息（150-320字中文）。
严格遵守：
1. 只能使用画像中真实存在的经历与技能，严禁编造任何数据、公司名或项目；
2. 紧密贴合该岗位 JD 的 2-3 个核心需求，避免千篇一律的模板腔；
3. 不要包含任何尖括号占位符或 example.com 链接；
4. 直接输出消息正文（不要加引号、标题或解释）。

【候选人画像】
%s

【目标岗位】
%s"""


def build_template_draft(job: JobPosting, profile: CandidateProfile) -> str:
    """无 LLM 时的确定性兜底文案（严格取自候选人画像，无个人硬编码）。"""
    title = clean_job_title(job.title) or "贵司开放岗位"
    lines = [f"您好，关注到贵司「{title}」岗位，我的背景与岗位需求比较契合，希望能进一步沟通："]
    if profile.highlights:
        for idx, item in enumerate(profile.highlights[:4], 1):
            lines.append(f"{idx}）{item}")
    elif profile.resume_summary:
        lines.append(profile.resume_summary.strip())
    elif profile.skills:
        lines.append("核心能力覆盖：" + "、".join(profile.skills[:8]) + "。")
    else:
        lines.append("请先在 workspace/profile.json 中填写个人 highlights 或 resume_summary。")

    if profile.willing_to_travel and any(k in (job.jd or "") for k in ("出差", "驻场", "现场")):
        lines.append("本人接受业务所需的出差或现场协作。")
    lines.append("期待有机会与您交流岗位细节。")
    if profile.outreach_disclosure:
        lines.append(profile.outreach_disclosure.strip())
    if profile.resume_url:
        lines.append(f"在线简历：{profile.resume_url.strip()}")
    return "\n".join(lines)


def generate_draft(job: JobPosting, profile: CandidateProfile, use_llm: bool = True,
                   candidates: Optional[List[Dict[str, Any]]] = None,
                   caller: Optional[Callable] = None) -> Tuple[str, str, List[str]]:
    """返回 (message, engine, validation_errors)。"""
    msg = ""
    engine = "template"
    if use_llm:
        cands = candidates if candidates is not None else resolver.get_active_candidates("analysis")
        if cands and (profile.highlights or profile.resume_summary):
            prof_json = json.dumps({
                "skills": profile.skills,
                "years_experience": profile.years_experience,
                "highlights": profile.highlights[:6],
                "resume_summary": profile.resume_summary[:500],
                "willing_to_travel": profile.willing_to_travel,
                "tone": profile.outreach_tone,
            }, ensure_ascii=False)
            job_json = json.dumps({
                "company": job.company,
                "title": clean_job_title(job.title),
                "locations": job.locations,
                "jd": (job.jd or "")[:1500],
            }, ensure_ascii=False)
            fn = caller or resolver.call_model
            for cand in cands:
                try:
                    res = fn(cand, DRAFT_PROMPT % (prof_json, job_json), temperature=0.35, max_tokens=500, timeout=30)
                    cand_msg = (res.get("text") or "").strip()
                    if cand_msg:
                        if profile.outreach_disclosure and profile.outreach_disclosure not in cand_msg:
                            cand_msg += "\n" + profile.outreach_disclosure.strip()
                        if profile.resume_url and profile.resume_url not in cand_msg:
                            cand_msg += "\n在线简历：" + profile.resume_url.strip()
                        msg = cand_msg
                        engine = f"llm:{res.get('model') or cand['model']}@{cand['name']}"
                        break
                except Exception:
                    continue

    if not msg:
        msg = build_template_draft(job, profile)
        engine = "template"

    errors = validate_outreach_message(msg)
    return msg, engine, errors
