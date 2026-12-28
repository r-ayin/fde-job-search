"""配置加载、工作区隔离与发送前反占位符硬门禁。"""

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

from .models import CandidateProfile

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_DIR = Path(os.environ.get("JOBPILOT_WORKSPACE") or (REPO_ROOT / "workspace"))
PROFILE_PATH = WORKSPACE_DIR / "profile.json"
COMPANIES_PATH = WORKSPACE_DIR / "companies.json"
MODEL_CONFIG_PATH = WORKSPACE_DIR / "model_config.json"
DB_PATH = WORKSPACE_DIR / "jobs.db"
PACING_STATE_PATH = WORKSPACE_DIR / "pacing_state.json"

EXAMPLES_DIR = REPO_ROOT / "config" / "examples"

# 反占位符门禁：绝不允许把脱敏模板/示例域名发给真实招聘方
PLACEHOLDER_PATTERNS = [
    re.compile(r"https?://example\.com", re.I),
    re.compile(r"<[^>]{2,40}(?:已脱敏|请填写|替换|TODO|YOUR_)[^>]*>", re.I),
    re.compile(r"\{\{[^{}]+\}\}"),
    re.compile(r"\b(?:TODO|FIXME|PLACEHOLDER)\b"),
    re.compile(r"请替换为你的|请在此填写|请(?:先)?在\s+workspace/profile\.json|替换为你自己的"),
]


def ensure_workspace(ws_dir: Path = None) -> Path:
    root = Path(ws_dir) if ws_dir else WORKSPACE_DIR
    root.mkdir(parents=True, exist_ok=True)
    return root


def load_profile(path: Path = None) -> CandidateProfile:
    target = Path(path) if path else PROFILE_PATH
    if not target.is_file():
        return CandidateProfile()
    data = json.loads(target.read_text(encoding="utf-8"))
    return CandidateProfile.from_dict(data)


def save_profile(profile: CandidateProfile, path: Path = None) -> Path:
    target = Path(path) if path else PROFILE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(profile.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def load_companies(path: Path = None) -> Dict[str, Any]:
    target = Path(path) if path else COMPANIES_PATH
    if not target.is_file():
        example = EXAMPLES_DIR / "companies.example.json"
        if example.is_file():
            return json.loads(example.read_text(encoding="utf-8"))
        return {"mokahr": [], "beisen": []}
    return json.loads(target.read_text(encoding="utf-8"))


def find_placeholders(text: str) -> List[str]:
    """检测文本中是否包含未替换的占位符/示例链接。"""
    hits = []
    s = str(text or "")
    for pat in PLACEHOLDER_PATTERNS:
        for m in pat.finditer(s):
            hits.append(m.group(0))
    return hits


def validate_outreach_message(text: str) -> List[str]:
    """发送前硬校验：检查非空、合理长度及零占位符残留。"""
    errors = []
    s = str(text or "").strip()
    if len(s) < 15:
        errors.append("招呼语过短（少于 15 字）")
    if len(s) > 1500:
        errors.append("招呼语过长（超过 1500 字，易触发平台截断或风控）")
    ph = find_placeholders(s)
    if ph:
        errors.append("检测到未替换的模板占位符（禁止实发）: " + ", ".join(ph[:3]))
    return errors
