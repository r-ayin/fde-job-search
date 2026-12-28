"""AI Agent 自动模型匹配与双能力（JD/简历分析 + 视觉多模态）实测引擎。

特性：
  1. 自动识别宿主 Agent 环境（Antigravity / Claude Code / Codex / Cursor / Gemini CLI /
     OpenCode / DSH / 本地 Ollama），按 Agent 原生优先级匹配对应模型；
  2. 纯标准库支持 OpenAI / Anthropic / Gemini / Ollama 四种协议（严格 TLS 校验）；
  3. 双项实证能力探针：
     - 文本分析探针：含「ReAct Agent（非前端 React）」「不要求 Java（否定语境）」真实语义陷阱，
       验证模型能产出合法 JSON 且具备准确 JD/简历分析理解力；
     - 视觉多模态探针：纯标准库生成确定性 PNG 测试图（上红下蓝），实测接口接受图像载荷并能
       真实理解视觉特征（用于图片型 JD 解析、验证码/风控弹窗识别、发送前页面视觉核验）；
  4. 自动拆分路由：若主模型仅支持文本（如 DeepSeek），自动继续匹配支持视觉的备选模型；
     对未带 vl 命名的未知模型，实测阶段会做实证多模态探活而非盲目按命名排除；
  5. 零明文密钥落盘：model_config.json（0600 权限）仅记录 env_var / secret_ref。
"""

import base64
import json
import os
import re
import ssl
import struct
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..config import MODEL_CONFIG_PATH

VISION_HINT_RE = re.compile(
    r"(gpt-4o|gpt-4\.1|gpt-5|o1|o3|o4|claude-3|claude-4|claude-sonnet|claude-opus|"
    r"claude-haiku|gemini-|qwen.*vl|qvq|deepseek-vl|glm-4v|glm-4\.5v|internvl|llava|minicpm-v|"
    r"pixtral|llama3\.2-vision|gemma3|moondream|kimi-k2\.5|doubao-.*vision|step-1v)",
    re.I,
)
TEXT_ONLY_RE = re.compile(
    r"^(deepseek-chat|deepseek-reasoner|deepseek-r1|deepseek-v3|qwen-turbo|qwen-plus|qwen-max|moonshot-v1)",
    re.I,
)


class ModelError(RuntimeError):
    pass


class AuthError(ModelError):
    pass


class RateLimitedError(ModelError):
    pass


class UnsupportedCapabilityError(ModelError):
    pass


def detect_host_agent(env: Optional[Dict[str, str]] = None) -> str:
    e = env if env is not None else os.environ
    checks = [
        ("antigravity", lambda d: any(k.startswith("ANTIGRAVITY_") for k in d)),
        ("claude-code", lambda d: bool(d.get("CLAUDECODE") or any(k.startswith("CLAUDE_CODE") for k in d))),
        ("codex", lambda d: any(k.startswith("CODEX_") for k in d)),
        ("cursor", lambda d: any(k.startswith("CURSOR_") for k in d)),
        ("gemini-cli", lambda d: bool(d.get("GEMINI_CLI") or d.get("GEMINI_CLI_SYSTEM_SETTINGS_PATH"))),
        ("opencode", lambda d: any(k.startswith("OPENCODE_") for k in d)),
        ("dsh", lambda d: any(k.startswith("DSH_") for k in d)),
    ]
    for name, pred in checks:
        if pred(e):
            return name
    return "standalone"


def _agent_preferred_order(agent_name: str) -> List[str]:
    base = [
        "explicit_project", "gemini", "anthropic", "openai", "dashscope",
        "deepseek", "openrouter", "siliconflow", "zhipu", "moonshot",
        "volcengine", "ollama",
    ]
    priority = {
        "antigravity": ["explicit_project", "gemini", "anthropic", "openai"],
        "gemini-cli": ["explicit_project", "gemini", "openai", "anthropic"],
        "claude-code": ["explicit_project", "anthropic", "openai", "gemini"],
        "codex": ["explicit_project", "openai", "anthropic", "gemini"],
        "cursor": ["explicit_project", "openai", "anthropic", "gemini"],
        "dsh": ["explicit_project", "deepseek", "dashscope", "gemini", "openai", "anthropic"],
        "opencode": ["explicit_project", "openrouter", "openai", "anthropic", "gemini"],
    }
    head = priority.get(agent_name, ["explicit_project"])
    return head + [x for x in base if x not in head]


def _read_json_safe(path: Any) -> Dict[str, Any]:
    try:
        p = Path(path).expanduser()
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def _probe_ollama_models(base_url: str, timeout: float = 1.5) -> List[str]:
    try:
        req = urllib.request.Request(base_url.rstrip("/") + "/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        return [m.get("name") for m in (data.get("models") or []) if m.get("name")]
    except Exception:
        return []


def _infer_vision_support(model_name: str, explicit: Optional[bool] = None) -> bool:
    if explicit is not None:
        return bool(explicit)
    m = str(model_name or "")
    if TEXT_ONLY_RE.search(m):
        return False
    return bool(VISION_HINT_RE.search(m))


def make_candidate(name: str, protocol: str, base_url: str, model: str,
                   key_env: str = "", api_key: str = "", auth_style: str = "bearer",
                   supports_vision: Optional[bool] = None, source: str = "env",
                   headers: Optional[Dict[str, str]] = None, secret_ref: str = "") -> Dict[str, Any]:
    return {
        "name": name,
        "protocol": protocol,
        "base_url": str(base_url or "").rstrip("/"),
        "model": str(model or "").strip(),
        "key_env": key_env,
        "api_key": api_key,
        "auth_style": auth_style,
        "supports_vision": _infer_vision_support(model, supports_vision),
        "source": source,
        "headers": dict(headers or {}),
        "secret_ref": secret_ref,
    }


def _load_dotenv_file(dotenv_path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        if not dotenv_path.is_file():
            return out
        for line in dotenv_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and v:
                out[k] = v
    except OSError:
        pass
    return out


def _effective_env(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    if env is not None:
        return dict(env)
    merged = _load_dotenv_file(MODEL_CONFIG_PATH.parents[1] / ".env")
    merged.update(os.environ)
    return merged


def _resolve_secret(candidate: Dict[str, Any], env: Optional[Dict[str, str]] = None) -> str:
    e = _effective_env(env)
    if candidate.get("api_key"):
        return str(candidate["api_key"])
    key_env = candidate.get("key_env") or ""
    if key_env and e.get(key_env):
        return str(e[key_env]).strip()
    ref = candidate.get("secret_ref") or ""
    if ref.startswith("claude_settings:"):
        cenv = _read_json_safe("~/.claude/settings.json").get("env") or {}
        k = ref.split(":", 1)[1]
        if cenv.get(k):
            return str(cenv[k]).strip()
    if ref == "codex_auth:OPENAI_API_KEY":
        cdata = _read_json_safe("~/.codex/auth.json")
        if cdata.get("OPENAI_API_KEY"):
            return str(cdata["OPENAI_API_KEY"]).strip()
    return ""


def discover_candidates(env: Optional[Dict[str, str]] = None, include_local_probe: bool = True) -> Dict[str, Any]:
    e = _effective_env(env)
    agent = detect_host_agent(e)
    buckets: Dict[str, List[Any]] = {}

    def add(bucket: str, cand: Dict[str, Any], role: str = "both") -> None:
        buckets.setdefault(bucket, []).append((cand, role))

    # 1. 项目显式环境变量（按协议匹配默认 base_url 与 auth_style，未命中 TEXT_ONLY_RE 时允许纳入视觉实证探活）
    default_bases = {
        "openai": "https://api.openai.com/v1",
        "anthropic": "https://api.anthropic.com",
        "gemini": "https://generativelanguage.googleapis.com/v1beta",
        "ollama": "http://127.0.0.1:11434",
    }
    if e.get("JOBPILOT_LLM_API_KEY") or e.get("LLM_API_KEY"):
        key_env = "JOBPILOT_LLM_API_KEY" if e.get("JOBPILOT_LLM_API_KEY") else "LLM_API_KEY"
        proto = (e.get("JOBPILOT_LLM_PROTOCOL") or e.get("LLM_PROTOCOL") or "openai").lower()
        base = e.get("JOBPILOT_LLM_BASE_URL") or e.get("LLM_BASE_URL") or default_bases.get(proto, "https://api.openai.com/v1")
        model = e.get("JOBPILOT_LLM_MODEL") or e.get("LLM_MODEL") or "gpt-4o-mini"
        auth_st = "x-api-key" if proto == "anthropic" else ("x-goog-api-key" if proto == "gemini" else "bearer")
        vis_ok = not bool(TEXT_ONLY_RE.search(model))
        add("explicit_project", make_candidate(
            "project-llm", proto, base, model, key_env=key_env,
            auth_style=auth_st, supports_vision=vis_ok, source="env:" + key_env), "both")

    if e.get("JOBPILOT_VISION_API_KEY") or e.get("VISION_API_KEY"):
        key_env = "JOBPILOT_VISION_API_KEY" if e.get("JOBPILOT_VISION_API_KEY") else "VISION_API_KEY"
        base = (e.get("JOBPILOT_VISION_BASE_URL") or e.get("VISION_API_BASE")
                or e.get("JOBPILOT_LLM_BASE_URL") or "https://api.openai.com/v1")
        model = e.get("JOBPILOT_VISION_MODEL") or e.get("VISION_MODEL") or "gpt-4o-mini"
        proto = (e.get("JOBPILOT_VISION_PROTOCOL") or e.get("VISION_PROTOCOL") or
                 ("anthropic" if "/messages" in base else "openai")).lower()
        add("explicit_project", make_candidate(
            "project-vision", proto, base, model, key_env=key_env,
            auth_style="x-api-key" if proto == "anthropic" else "bearer",
            supports_vision=True, source="env:" + key_env), "vision")

    # 2. Gemini / Antigravity / Google
    for gkey in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if e.get(gkey):
            add("gemini", make_candidate(
                "gemini", "gemini",
                e.get("GEMINI_BASE_URL") or "https://generativelanguage.googleapis.com/v1beta",
                e.get("GEMINI_MODEL") or "gemini-2.5-flash",
                key_env=gkey, auth_style="x-goog-api-key", supports_vision=True, source="env:" + gkey), "both")
            break

    # 3. Claude Code / Anthropic（ANTHROPIC_AUTH_TOKEN 走 bearer，ANTHROPIC_API_KEY 走 x-api-key）
    cenv = _read_json_safe("~/.claude/settings.json").get("env") or {}
    akey, aref, auth_st = "", "", "x-api-key"
    if e.get("ANTHROPIC_API_KEY"):
        akey, auth_st = "ANTHROPIC_API_KEY", "x-api-key"
    elif e.get("ANTHROPIC_AUTH_TOKEN"):
        akey, auth_st = "ANTHROPIC_AUTH_TOKEN", "bearer"
    elif cenv.get("ANTHROPIC_API_KEY"):
        aref, auth_st = "claude_settings:ANTHROPIC_API_KEY", "x-api-key"
    elif cenv.get("ANTHROPIC_AUTH_TOKEN"):
        aref, auth_st = "claude_settings:ANTHROPIC_AUTH_TOKEN", "bearer"
    if akey or aref:
        add("anthropic", make_candidate(
            "anthropic", "anthropic",
            e.get("ANTHROPIC_BASE_URL") or cenv.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com",
            e.get("ANTHROPIC_MODEL") or cenv.get("ANTHROPIC_MODEL") or "claude-sonnet-4-20250514",
            key_env=akey, secret_ref=aref, auth_style=auth_st, supports_vision=True,
            source="env:" + akey if akey else "claude-settings"), "both")

    # 4. OpenAI / Codex / Cursor（支持 ~/.codex/auth.json 自动发现）
    codex_auth = _read_json_safe("~/.codex/auth.json")
    if e.get("OPENAI_API_KEY") or codex_auth.get("OPENAI_API_KEY"):
        omodel = e.get("OPENAI_MODEL") or "gpt-4o-mini"
        add("openai", make_candidate(
            "openai", "openai",
            e.get("OPENAI_BASE_URL") or "https://api.openai.com/v1", omodel,
            key_env="OPENAI_API_KEY" if e.get("OPENAI_API_KEY") else "",
            secret_ref="" if e.get("OPENAI_API_KEY") else "codex_auth:OPENAI_API_KEY",
            supports_vision=not bool(TEXT_ONLY_RE.search(omodel)),
            source="env:OPENAI_API_KEY" if e.get("OPENAI_API_KEY") else "codex-auth"), "both")

    # 5. DashScope / Qwen
    for dkey in ("DASHSCOPE_API_KEY", "QWEN_API_KEY"):
        if e.get(dkey):
            dbase = e.get("DASHSCOPE_BASE_URL") or "https://dashscope.aliyuncs.com/compatible-mode/v1"
            add("dashscope", make_candidate("dashscope-text", "openai", dbase, e.get("DASHSCOPE_MODEL") or "qwen-plus",
                                            key_env=dkey, supports_vision=False, source="env:" + dkey), "analysis")
            add("dashscope", make_candidate("dashscope-vl", "openai", dbase, e.get("DASHSCOPE_VISION_MODEL") or "qwen-vl-max",
                                            key_env=dkey, supports_vision=True, source="env:" + dkey), "vision")
            break

    # 6. DeepSeek / DSH
    if e.get("DEEPSEEK_API_KEY"):
        add("deepseek", make_candidate(
            "deepseek", "openai",
            e.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1",
            e.get("DEEPSEEK_MODEL") or "deepseek-chat",
            key_env="DEEPSEEK_API_KEY", supports_vision=False, source="env:DEEPSEEK_API_KEY"), "analysis")

    # 7. OpenRouter / SiliconFlow / Zhipu / Moonshot / Volcengine
    if e.get("OPENROUTER_API_KEY"):
        orm = e.get("OPENROUTER_MODEL") or "google/gemini-2.5-flash"
        add("openrouter", make_candidate("openrouter", "openai", "https://openrouter.ai/api/v1", orm,
                                         key_env="OPENROUTER_API_KEY", supports_vision=_infer_vision_support(orm, True),
                                         source="env:OPENROUTER_API_KEY"), "both")
    if e.get("SILICONFLOW_API_KEY"):
        sfb = "https://api.siliconflow.cn/v1"
        add("siliconflow", make_candidate("siliconflow-text", "openai", sfb, e.get("SILICONFLOW_MODEL") or "Qwen/Qwen2.5-72B-Instruct",
                                          key_env="SILICONFLOW_API_KEY", supports_vision=False, source="env:SILICONFLOW_API_KEY"), "analysis")
        add("siliconflow", make_candidate("siliconflow-vl", "openai", sfb, e.get("SILICONFLOW_VISION_MODEL") or "Qwen/Qwen2.5-VL-72B-Instruct",
                                          key_env="SILICONFLOW_API_KEY", supports_vision=True, source="env:SILICONFLOW_API_KEY"), "vision")
    if e.get("ZHIPU_API_KEY"):
        zb = "https://open.bigmodel.cn/api/paas/v4"
        add("zhipu", make_candidate("zhipu-text", "openai", zb, e.get("ZHIPU_MODEL") or "glm-4-flash",
                                    key_env="ZHIPU_API_KEY", supports_vision=False, source="env:ZHIPU_API_KEY"), "analysis")
        add("zhipu", make_candidate("zhipu-vl", "openai", zb, e.get("ZHIPU_VISION_MODEL") or "glm-4v-flash",
                                    key_env="ZHIPU_API_KEY", supports_vision=True, source="env:ZHIPU_API_KEY"), "vision")
    if e.get("MOONSHOT_API_KEY"):
        add("moonshot", make_candidate("moonshot", "openai", "https://api.moonshot.cn/v1",
                                       e.get("MOONSHOT_MODEL") or "kimi-k2.5",
                                       key_env="MOONSHOT_API_KEY", source="env:MOONSHOT_API_KEY"), "both")
    if e.get("ARK_API_KEY") and e.get("ARK_MODEL"):
        add("volcengine", make_candidate("volcengine-ark", "openai", "https://ark.cn-beijing.volces.com/api/v3",
                                         e["ARK_MODEL"], key_env="ARK_API_KEY",
                                         supports_vision=True, source="env:ARK_API_KEY"), "both")

    # 8. 本地 Ollama
    if include_local_probe:
        obase = (e.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
        if not obase.startswith("http"):
            obase = "http://" + obase
        models = _probe_ollama_models(obase)
        vl_models = [m for m in models if VISION_HINT_RE.search(m)]
        txt_models = [m for m in models if m not in vl_models] or vl_models
        if txt_models:
            add("ollama", make_candidate("ollama-text", "ollama", obase, txt_models[0],
                                         supports_vision=(txt_models[0] in vl_models), source="local:ollama"), "analysis")
        if vl_models:
            add("ollama", make_candidate("ollama-vl", "ollama", obase, vl_models[0],
                                         supports_vision=True, source="local:ollama"), "vision")

    order = _agent_preferred_order(agent)
    analysis_list, vision_list = [], []
    seen_a, seen_v = set(), set()
    for bucket in order:
        for cand, role in buckets.get(bucket, []):
            sig = (cand["protocol"], cand["base_url"], cand["model"])
            if role in ("analysis", "both") and sig not in seen_a:
                seen_a.add(sig)
                analysis_list.append(cand)
            if role in ("vision", "both") and cand.get("supports_vision") and sig not in seen_v:
                seen_v.add(sig)
                vision_list.append(cand)
    return {
        "agent": agent,
        "analysis_candidates": analysis_list,
        "vision_candidates": vision_list,
    }


def call_model(candidate: Dict[str, Any], prompt_text: str,
               images: Optional[List[Dict[str, str]]] = None,
               temperature: float = 0.1, max_tokens: int = 800,
               timeout: int = 35, max_response_bytes: int = 262144,
               env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    protocol = (candidate.get("protocol") or "openai").lower()
    base = str(candidate.get("base_url") or "").rstrip("/")
    model = str(candidate.get("model") or "").strip()
    key = _resolve_secret(candidate, env=env)
    if protocol != "ollama" and not key:
        raise AuthError(f"provider {candidate.get('name')} 缺少可用 API Key")

    headers = {"Content-Type": "application/json", "User-Agent": "jobpilot/2.0"}
    headers.update(candidate.get("headers") or {})
    imgs = images or []

    if protocol == "anthropic":
        url = base if base.endswith("/messages") else (base + "/messages" if base.endswith("/v1") else base + "/v1/messages")
        headers.setdefault("anthropic-version", "2023-06-01")
        if candidate.get("auth_style") == "bearer":
            headers["Authorization"] = "Bearer " + key
        else:
            headers["x-api-key"] = key
        content: Any = [
            {"type": "image", "source": {"type": "base64", "media_type": img.get("media_type", "image/png"), "data": img["data_b64"]}}
            for img in imgs
        ] + [{"type": "text", "text": prompt_text}] if imgs else prompt_text
        payload = {"model": model, "max_tokens": int(max_tokens), "temperature": float(temperature),
                   "messages": [{"role": "user", "content": content}]}
    elif protocol == "gemini":
        url = f"{base}/models/{model}:generateContent"
        headers["x-goog-api-key"] = key
        parts: List[Dict[str, Any]] = [
            {"inline_data": {"mime_type": img.get("media_type", "image/png"), "data": img["data_b64"]}}
            for img in imgs
        ]
        parts.append({"text": prompt_text})
        payload = {"contents": [{"role": "user", "parts": parts}],
                   "generationConfig": {"temperature": float(temperature), "maxOutputTokens": int(max_tokens)}}
    elif protocol == "ollama":
        url = base + "/api/chat"
        msg: Dict[str, Any] = {"role": "user", "content": prompt_text}
        if imgs:
            msg["images"] = [img["data_b64"] for img in imgs]
        payload = {"model": model, "stream": False,
                   "options": {"temperature": float(temperature), "num_predict": int(max_tokens)},
                   "messages": [msg]}
    else:
        url = base if base.endswith("/chat/completions") else base + "/chat/completions"
        if candidate.get("auth_style") == "x-api-key":
            headers["x-api-key"] = key
        else:
            headers["Authorization"] = "Bearer " + key
        if imgs:
            content = [{"type": "text", "text": prompt_text}] + [
                {"type": "image_url", "image_url": {"url": f"data:{img.get('media_type', 'image/png')};base64,{img['data_b64']}"}}
                for img in imgs
            ]
        else:
            content = prompt_text
        payload = {"model": model, "max_tokens": int(max_tokens), "temperature": float(temperature),
                   "messages": [{"role": "user", "content": content}]}

    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
            data = json.loads(resp.read(int(max_response_bytes)).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read(512).decode("utf-8", errors="replace")
        except Exception:
            pass
        if e.code in (401, 402, 403):
            raise AuthError(f"{candidate.get('name')} HTTP {e.code}") from e
        if e.code == 429:
            raise RateLimitedError(f"{candidate.get('name')} HTTP 429") from e
        if e.code == 400 and imgs and re.search(r"image|vision|multimodal|unsupported|content", body, re.I):
            raise UnsupportedCapabilityError(f"{candidate.get('name')}/{model} 不支持视觉输入: {body[:120]}") from e
        raise ModelError(f"{candidate.get('name')} HTTP {e.code}: {body[:160]}") from e
    except Exception as e:
        raise ModelError(f"{candidate.get('name')} 失败: {type(e).__name__}: {str(e)[:120]}") from e

    latency_ms = int((time.monotonic() - t0) * 1000)
    if protocol == "anthropic":
        text = " ".join(c.get("text", "") for c in (data.get("content") or []) if c.get("type") == "text")
        used_model = data.get("model") or model
    elif protocol == "gemini":
        cands = data.get("candidates") or []
        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
        text = " ".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text"))
        used_model = data.get("modelVersion") or model
    elif protocol == "ollama":
        text = ((data.get("message") or {}).get("content")) or ""
        used_model = data.get("model") or model
    else:
        choices = data.get("choices") or []
        text = ((choices[0].get("message") or {}).get("content")) if choices else ""
        if isinstance(text, list):
            text = " ".join(x.get("text", "") for x in text if isinstance(x, dict))
        used_model = data.get("model") or model
    return {"text": str(text or ""), "model": used_model, "latency_ms": latency_ms}


def extract_json_obj(text: str) -> Dict[str, Any]:
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", str(text or "").strip())
    start = cleaned.find("{")
    if start < 0:
        raise ValueError("响应不含 JSON 对象")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(cleaned)):
        ch = cleaned[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(cleaned[start:i + 1])
    raise ValueError("JSON 括号不平衡")


def make_vision_probe_png(width: int = 64, height: int = 64) -> bytes:
    """纯标准库生成确定性 PNG 测试图（上红下蓝），零 Pillow 依赖。"""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    rows = bytearray()
    for y in range(height):
        rows.append(0)
        rgb = b"\xe5\x24\x21" if y < height // 2 else b"\x1d\x4e\xd8"
        rows.extend(rgb * width)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


ANALYSIS_PROBE_PROMPT = """你是通用岗位匹配分析专家。根据候选人画像与岗位 JD，严格只输出一个 JSON 对象（不要 markdown 代码块）：
{"score":0-100整数,"grade":"S|A|B|C|Skip","requires_java":true或false,"requires_frontend_react":true或false,"matched_evidence":[字符串],"gaps":[字符串]}
候选人：目标城市=成都，技能=[Python, Agent编排, RAG]，不熟悉=[Java, React前端]
岗位 JD：成都 AI 应用工程师，25-35K，负责 Python Agent 与 ReAct 推理链落地，不要求 Java 开发经验，也无需前端 React。"""

VISION_PROBE_PROMPT = """请观察这张图片，严格只输出一个 JSON 对象（不要 markdown 代码块）：
{"top_color":"red|blue|green|other","bottom_color":"red|blue|green|other","has_captcha_or_dialog":true或false,"summary":"一句话描述"}"""


def probe_analysis_capability(candidate: Dict[str, Any], caller: Optional[Callable] = None,
                              timeout: int = 25, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    fn = caller or call_model
    try:
        kwargs = {"images": None, "temperature": 0.0, "max_tokens": 300, "timeout": timeout}
        if caller is None and env is not None:
            kwargs["env"] = env
        res = fn(candidate, ANALYSIS_PROBE_PROMPT, **kwargs)
        obj = extract_json_obj(res["text"])
        score = int(obj.get("score", -1))
        checks = {
            "valid_json": isinstance(obj, dict),
            "score_reasonable": 65 <= score <= 100,
            "negation_understood": obj.get("requires_java") is False,
            "react_disambiguated": obj.get("requires_frontend_react") is False,
        }
        passed = all(checks.values())
        return {
            "ok": passed,
            "provider": candidate["name"],
            "model": res.get("model") or candidate["model"],
            "protocol": candidate["protocol"],
            "latency_ms": res.get("latency_ms", 0),
            "checks": checks,
            "error": "" if passed else "分析能力校验未通过: " + json.dumps(checks, ensure_ascii=False),
        }
    except Exception as e:
        return {
            "ok": False, "provider": candidate["name"], "model": candidate["model"],
            "protocol": candidate["protocol"], "latency_ms": 0, "checks": {}, "error": str(e)[:180],
        }


def probe_vision_capability(candidate: Dict[str, Any], caller: Optional[Callable] = None,
                            timeout: int = 35, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    fn = caller or call_model
    png_b64 = base64.b64encode(make_vision_probe_png()).decode("ascii")
    try:
        kwargs = {
            "images": [{"media_type": "image/png", "data_b64": png_b64}],
            "temperature": 0.0, "max_tokens": 220, "timeout": timeout,
        }
        if caller is None and env is not None:
            kwargs["env"] = env
        res = fn(candidate, VISION_PROBE_PROMPT, **kwargs)
        obj = extract_json_obj(res["text"])
        top = str(obj.get("top_color") or "").lower()
        bot = str(obj.get("bottom_color") or "").lower()
        checks = {
            "valid_json": isinstance(obj, dict),
            "top_red": top in ("red", "红", "红色"),
            "bottom_blue": bot in ("blue", "蓝", "蓝色"),
            "no_false_captcha": obj.get("has_captcha_or_dialog") is False,
        }
        passed = all(checks.values())
        return {
            "ok": passed,
            "provider": candidate["name"],
            "model": res.get("model") or candidate["model"],
            "protocol": candidate["protocol"],
            "latency_ms": res.get("latency_ms", 0),
            "checks": checks,
            "error": "" if passed else "视觉能力校验未通过: " + json.dumps(checks, ensure_ascii=False),
        }
    except Exception as e:
        return {
            "ok": False, "provider": candidate["name"], "model": candidate["model"],
            "protocol": candidate["protocol"], "latency_ms": 0, "checks": {}, "error": str(e)[:180],
        }


def _strip_secrets(cand: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not cand:
        return None
    return {
        "name": cand["name"], "protocol": cand["protocol"], "base_url": cand["base_url"],
        "model": cand["model"], "key_env": cand.get("key_env") or "",
        "auth_style": cand.get("auth_style") or "bearer",
        "supports_vision": bool(cand.get("supports_vision")),
        "source": cand.get("source") or "", "secret_ref": cand.get("secret_ref") or "",
    }


def save_model_config(report: Dict[str, Any], path: Optional[Path] = None) -> Path:
    target = Path(path) if path else MODEL_CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "agent": report.get("agent"),
        "verified_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "analysis": _strip_secrets(report.get("selected_analysis")),
        "vision": _strip_secrets(report.get("selected_vision")),
        "analysis_verified": bool((report.get("analysis_probe") or {}).get("ok")),
        "vision_verified": bool((report.get("vision_probe") or {}).get("ok")),
        "analysis_probe": report.get("analysis_probe"),
        "vision_probe": report.get("vision_probe"),
    }
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, target)
    return target


def auto_match_and_verify(env: Optional[Dict[str, str]] = None, caller: Optional[Callable] = None,
                          include_local_probe: bool = True, verify_live: bool = True,
                          save: bool = False, config_path: Optional[Path] = None) -> Dict[str, Any]:
    disc = discover_candidates(env=env, include_local_probe=include_local_probe)
    a_cands, v_cands = disc["analysis_candidates"], disc["vision_candidates"]
    sel_a = sel_v = None
    a_probe = v_probe = None

    if verify_live:
        for cand in a_cands:
            res = probe_analysis_capability(cand, caller=caller, env=env)
            if a_probe is None:
                a_probe = res
            if res["ok"]:
                sel_a, a_probe = cand, res
                break
        for cand in v_cands:
            res = probe_vision_capability(cand, caller=caller, env=env)
            if v_probe is None:
                v_probe = res
            if res["ok"]:
                sel_v, v_probe = cand, res
                break
        if not sel_v:
            tried = {(c["protocol"], c["base_url"], c["model"]) for c in v_cands}
            for cand in a_cands:
                sig = (cand["protocol"], cand["base_url"], cand["model"])
                if sig in tried or TEXT_ONLY_RE.search(cand.get("model") or ""):
                    continue
                res = probe_vision_capability(cand, caller=caller, env=env)
                if v_probe is None:
                    v_probe = res
                if res["ok"]:
                    sel_v, v_probe = {**cand, "supports_vision": True}, res
                    break
    else:
        sel_a = a_cands[0] if a_cands else None
        sel_v = v_cands[0] if v_cands else None

    report = {
        "agent": disc["agent"],
        "selected_analysis": sel_a,
        "selected_vision": sel_v,
        "analysis_probe": a_probe,
        "vision_probe": v_probe,
        "analysis_candidates_count": len(a_cands),
        "vision_candidates_count": len(v_cands),
        "ready_for_analysis": bool(sel_a) and (not verify_live or bool(a_probe and a_probe.get("ok"))),
        "ready_for_vision": bool(sel_v) and (not verify_live or bool(v_probe and v_probe.get("ok"))),
    }
    if save:
        report["saved_path"] = str(save_model_config(report, path=config_path))
    return report


def get_active_candidates(role: str = "analysis", env: Optional[Dict[str, str]] = None,
                          config_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    out, seen = [], set()
    saved = _read_json_safe(config_path or MODEL_CONFIG_PATH)
    key = "analysis" if role == "analysis" else "vision"
    if saved.get(key):
        c = saved[key]
        if _resolve_secret(c, env=env) or c.get("protocol") == "ollama":
            sig = (c.get("protocol"), c.get("base_url"), c.get("model"))
            seen.add(sig)
            out.append(c)
    disc = discover_candidates(env=env, include_local_probe=False)
    for c in disc["analysis_candidates" if role == "analysis" else "vision_candidates"]:
        sig = (c["protocol"], c["base_url"], c["model"])
        if sig not in seen:
            seen.add(sig)
            out.append(c)
    return out
