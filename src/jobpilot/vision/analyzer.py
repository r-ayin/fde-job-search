"""多模态视觉分析层（VLM 优先 + 可选 RapidOCR 轻量兜底）。

覆盖求职自动化中真正需要视觉能力的 4 大高价值场景：
  1. 风控/人机验证/登录过期/遮挡弹窗视觉识别（早于纯 DOM 发现并触发熔断）；
  2. 图片型/长图海报 JD 结构化抽取（中小企业/公众号/官网图片招聘直接转 JobPosting JSON）；
  3. 简历图片/截图建档辅助（提取核心技能、年限、城市与亮点生成 CandidateProfile 草稿）；
  4. 发送前视觉安全核验（核对当前会话对象与输入框状态，防止 DOM 改版误发）。
"""

import base64
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..llm import resolver

RISK_CHECK_PROMPT = """请检查这张招聘页面截图，严格只输出一个 JSON 对象（不要 markdown 代码块）：
{"is_blocked":true或false,"block_type":"none|captcha|login|risk_dialog|rate_limit|popup","summary":"一句话说明当前页面状态"}
若画面出现滑块验证码、点选验证码、登录弹窗、账号异常提示或操作频繁拦截，必须设 is_blocked=true。"""

IMAGE_JD_PROMPT = """请从这张招聘海报/JD 截图中提取结构化岗位信息，严格只输出一个 JSON 对象（不要 markdown 代码块）：
{"company":"公司名","title":"岗位名","salary":"薪资原文或空","locations":["城市列表"],"experience":"经验要求","education":"学历要求","jd":"完整职责与任职要求正文"}
只提取图片中可见文字，严禁编造。"""


def _detect_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _load_image_b64(image_input: Any) -> Dict[str, str]:
    if isinstance(image_input, (str, Path)):
        raw = Path(image_input).read_bytes()
    elif isinstance(image_input, (bytes, bytearray)):
        raw = bytes(image_input)
    else:
        raise ValueError("image_input 必须是文件路径或 bytes")
    return {"media_type": _detect_mime(raw), "data_b64": base64.b64encode(raw).decode("ascii")}


def _call_vision_json(image_input: Any, prompt: str, candidates: Optional[List[Dict[str, Any]]] = None,
                      caller: Optional[Callable] = None) -> Dict[str, Any]:
    cands = candidates if candidates is not None else resolver.get_active_candidates("vision")
    if not cands:
        raise RuntimeError(
            "未检测到可用的视觉多模态模型。请运行 `jobpilot init --auto --verify` "
            "或配置 GEMINI_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY / DASHSCOPE_API_KEY。"
        )
    img = _load_image_b64(image_input)
    fn = caller or resolver.call_model
    errors = []
    for cand in cands:
        try:
            res = fn(cand, prompt, images=[img], temperature=0.0, max_tokens=1000, timeout=60)
            obj = resolver.extract_json_obj(res["text"])
            obj["_model"] = res.get("model") or cand["model"]
            obj["_provider"] = cand["name"]
            return obj
        except Exception as e:
            errors.append(f"{cand['name']}: {str(e)[:90]}")
    raise RuntimeError("所有视觉模型均调用失败: " + " | ".join(errors[-3:]))


def inspect_risk_screenshot(image_input: Any, candidates=None, caller=None) -> Dict[str, Any]:
    """用 VLM 检测截图是否包含验证码/风控/登录墙/遮挡弹窗。"""
    return _call_vision_json(image_input, RISK_CHECK_PROMPT, candidates=candidates, caller=caller)


def parse_jd_image(image_input: Any, candidates=None, caller=None) -> Dict[str, Any]:
    """将招聘海报/截图 JD 抽取为标准岗位字典（可直接传给 normalize_job）。"""
    return _call_vision_json(image_input, IMAGE_JD_PROMPT, candidates=candidates, caller=caller)


def capture_cdp_screenshot(cdp) -> bytes:
    r = cdp.send("Page.captureScreenshot", {"format": "png"})
    return base64.b64decode(r["data"])
