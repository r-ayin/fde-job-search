"""安全节奏投递执行器（默认 dry_run=True + 反占位符硬门禁 + 跨平台输入原语 + contenteditable 修复）。

修复的盲审 P0 缺陷：
  1. 默认 dry_run=True，实发必须显式开启 execute=True 且文案通过零占位符校验；
  2. 统一读取 JobPosting.company（彻底消除 company vs brand 字段断裂导致的 100% 失败）；
  3. 修正 contenteditable 写入长度校验（归一化换行空白后比较）与发送成功判定（允许残留 ≤1 字符的空行 `\n`）；
  4. dry-run 不再错误统计为 FAIL；
  5. 可选接入 VLM 截图风控核验（use_vision_guard=True）。
"""

import json
import re
import time
from typing import Callable, Optional, Tuple

from ..browser.dom import find_by_text
from ..browser.input_primitives import clear_field, insert_text, real_click
from ..browser.pacing import Pacing, RiskCircuitBreaker, is_risk_signal
from ..config import validate_outreach_message
from ..models import CandidateProfile, JobPosting, clean_job_title


def is_anonymized_company(company: str) -> bool:
    c = (company or "").strip()
    return c.startswith("某") or "某大型" in c or "某中型" in c or "某知名" in c


def norm_text(s: str) -> str:
    return re.sub(r"[\s（）()【】\[\]、,，.。·/\\\-_|]", "", str(s or "")).lower()


def normalized_msg_len(s: str) -> int:
    """消除 Chromium contenteditable 换行/CR 差异后的有效字符长度。"""
    return len(re.sub(r"\s+", "", str(s or "")))


def job_title_matches(expected: str, actual: str) -> bool:
    a, b = norm_text(expected), norm_text(actual)
    if not a or not b:
        return True
    return a in b or b in a


def identity_ok(conv: str, company: str, hr: str) -> bool:
    conv = conv or ""
    if hr and hr in conv:
        return True
    if company and company in conv:
        return True
    if is_anonymized_company(company):
        return True
    return False


JS_READ_CHAT = """
(() => {
  const cv = document.querySelector('.chat-conversation');
  const pc = document.querySelector('.chat-position-content');
  const el = document.getElementById('chat-input');
  const btn = [...document.querySelectorAll('div,button')].find(x => /^\\s*发送\\s*$/.test(x.innerText || ''));
  const r = btn ? btn.getBoundingClientRect() : null;
  const ir = el ? el.getBoundingClientRect() : null;
  const pcLines = pc ? pc.innerText.split('\\n').filter(Boolean) : [];
  const rawInput = el ? (el.innerText || '') : '';
  return JSON.stringify({
    url: location.href,
    body: (document.body.innerText || '').slice(0, 400),
    conv: cv ? cv.innerText.split('\\n').filter(Boolean).slice(0, 8).join(' / ') : null,
    posFirst: pcLines.length ? pcLines[0] : null,
    hasInput: !!el,
    inputText: rawInput,
    inputLen: rawInput.replace(/[\\r\\n]/g, '').length,
    btnDisabled: btn ? (btn.classList.contains('disabled') || btn.disabled === true || btn.getAttribute('aria-disabled') === 'true') : null,
    btnRect: r ? {x: r.x + r.width / 2, y: r.y + r.height / 2} : null,
    inputRect: ir ? {x: ir.x + ir.width / 2, y: ir.y + ir.height / 2} : null
  });
})()
"""


class SafeSender:
    def __init__(self, cdp, dry_run: bool = True, skip_open: bool = False,
                 use_vision_guard: bool = False, verbose: bool = True):
        self.cdp = cdp
        self.dry_run = bool(dry_run)
        self.skip_open = bool(skip_open)
        self.use_vision_guard = bool(use_vision_guard)
        self.verbose = verbose

    def log(self, *a):
        if self.verbose:
            print(*a, flush=True)

    def _focus(self):
        fn = getattr(self.cdp, "ensure_focus", None)
        if callable(fn):
            try:
                return fn()
            except Exception:
                return None
        return None

    def read_state(self) -> dict:
        raw = self.cdp.val(JS_READ_CHAT)
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def _vision_guard_check(self):
        if not self.use_vision_guard:
            return
        from ..vision.analyzer import capture_cdp_screenshot, inspect_risk_screenshot
        png = capture_cdp_screenshot(self.cdp)
        res = inspect_risk_screenshot(png)
        if res.get("is_blocked"):
            raise RiskCircuitBreaker(f"视觉风控哨兵拦截: {res.get('block_type')} - {res.get('summary')}")

    def _clear_chat_input(self) -> bool:
        for _ in range(4):
            clear_field(self.cdp)
            time.sleep(0.35)
            st = self.read_state()
            risk = is_risk_signal(st.get("url"), st.get("body"))
            if risk:
                raise RiskCircuitBreaker(f"清空输入框时触发风控: {risk}")
            if st.get("hasInput") is True and (st.get("inputLen") or 0) <= 1 and not (st.get("inputText") or "").strip():
                return True
        return False

    def send_job(self, job: JobPosting, message: str, profile: Optional[CandidateProfile] = None) -> Tuple[bool, str]:
        """对单个标准化 JobPosting 执行安全发送（或 dry-run 预演）。"""
        # 1. 发前硬门禁：占位符与长度校验
        msg_errors = validate_outreach_message(message)
        if msg_errors:
            return False, "message_blocked:" + "; ".join(msg_errors)

        company = job.company or ""
        hr = job.hr or ""
        expected_title = clean_job_title(job.title)

        # 2. 公司黑名单二次守门
        if profile:
            for bad in profile.exclude_companies:
                if bad and bad.lower() in company.lower():
                    return False, f"skip_excluded_company({bad})"

        if self.dry_run:
            return True, f"[dry-run]校验通过({company} | {expected_title[:20]} | {len(message)}字，未写入未发送)"

        # 3. 实发模式：进入岗位详情并打开沟通
        if not self.skip_open:
            if not job.eid:
                return False, "missing_eid_for_boss_navigation"
            self._focus()
            self.cdp.send("Page.navigate", {"url": f"https://www.zhipin.com/job_detail/{job.eid}.html"})
            ready = False
            for _ in range(16):
                time.sleep(1.2)
                st = self.read_state()
                risk = is_risk_signal(st.get("url"), st.get("body"))
                if risk:
                    raise RiskCircuitBreaker(f"详情页触发风控: {risk}")
                if job.eid in (st.get("url") or ""):
                    has_btn = self.cdp.val(
                        "!!([...document.querySelectorAll('a,div')]"
                        ".find(e=>/^(立即沟通|继续沟通)$/.test((e.innerText||'').trim())))"
                    )
                    if has_btn:
                        ready = True
                        break
            if not ready:
                return False, "detail_not_ready"

            self._vision_guard_check()
            loc = find_by_text(self.cdp, "立即沟通") or find_by_text(self.cdp, "继续沟通")
            if not loc:
                return False, "no_chat_button"
            real_click(self.cdp, loc["x"], loc["y"])
            for _ in range(20):
                time.sleep(1.0)
                if "/web/geek/chat" in (self.read_state().get("url") or ""):
                    break

        # 4. 等待聊天面板稳定 & 身份/岗位核对
        st = self.read_state()
        risk = is_risk_signal(st.get("url"), st.get("body"))
        if risk:
            raise RiskCircuitBreaker(f"聊天页触发风控: {risk}")
        if not identity_ok(st.get("conv") or "", company, hr):
            return False, f"panel_identity_mismatch(conv={(st.get('conv') or '')[:30]})"
        panel_title = clean_job_title(st.get("posFirst") or "")
        if panel_title and expected_title and not job_title_matches(expected_title, panel_title):
            return False, f"panel_title_mismatch({expected_title[:16]}!={panel_title[:16]})"

        ir = st.get("inputRect")
        if not ir:
            return False, "no_input_rect"
        self._focus()
        real_click(self.cdp, ir["x"], ir["y"])
        time.sleep(0.3)

        if not self._clear_chat_input():
            return False, "clear_input_failed"

        # 5. 换行安全插入正文 + 归一化长度校验（兼容 contenteditable）
        insert_text(self.cdp, message)
        time.sleep(0.5)
        st2 = self.read_state()
        if normalized_msg_len(st2.get("inputText") or "") != normalized_msg_len(message):
            return False, "write_len_mismatch(已中止未发送)"
        if st2.get("btnDisabled"):
            return False, "send_button_disabled"

        # 6. 真实坐标点击发送 + 风控校验 + 确认输入框存在且已清空
        for attempt in range(3):
            self._focus()
            loc = find_by_text(self.cdp, "发送")
            if not loc:
                return False, "no_send_button"
            real_click(self.cdp, loc["x"], loc["y"], settle=0.03)
            time.sleep(1.8)
            st3 = self.read_state()
            risk3 = is_risk_signal(st3.get("url"), st3.get("body"))
            if risk3:
                raise RiskCircuitBreaker(f"发送后触发风控信号: {risk3}")
            if st3.get("hasInput") is True and (st3.get("inputLen") or 0) == 0 and not (st3.get("inputText") or "").strip():
                return True, f"sent(attempt={attempt + 1})"
        return False, "send_not_confirmed_cleared"
