"""跨平台 CDP 真实输入原语（真实坐标点击 + 换行安全文本插入 + macOS/Win/Linux 清空适配）。"""

import random
import sys
import time

DEFAULT_MIN_DELAY = 0.045
DEFAULT_MAX_DELAY = 0.14


def real_click(cdp, x: float, y: float, settle: float = 0.08, pre_move: bool = True) -> None:
    """在 CSS 像素坐标 (x, y) 派发真实鼠标事件链（isTrusted=True）。"""
    if pre_move:
        cdp.send("Input.dispatchMouseEvent", {
            "type": "mouseMoved", "x": x, "y": y, "button": "none", "buttons": 0,
        })
        time.sleep(0.03)
    cdp.send("Input.dispatchMouseEvent", {
        "type": "mouseMoved", "x": x, "y": y, "button": "none", "buttons": 0,
    })
    time.sleep(settle)
    cdp.send("Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": x, "y": y,
        "button": "left", "buttons": 1, "clickCount": 1,
    })
    time.sleep(random.uniform(0.04, 0.10))
    cdp.send("Input.dispatchMouseEvent", {
        "type": "mouseReleased", "x": x, "y": y,
        "button": "left", "buttons": 0, "clickCount": 1,
    })


def insert_text(cdp, text: str) -> None:
    """一次性插入整段文本（含换行，不触发 Enter 发送，isTrusted=True）。"""
    cdp.send("Input.insertText", {"text": text})


def type_text(cdp, text: str, min_delay: float = DEFAULT_MIN_DELAY,
              max_delay: float = DEFAULT_MAX_DELAY, newline_as_enter: bool = False) -> None:
    """逐字符输入短文本（如搜索框）。

    含换行默认直接抛错，防止在「Enter 发送」的聊天框中误分段发出；
    仅当显式传 newline_as_enter=True 时才允许派发 Enter 键（修复旧版死代码 Bug）。
    """
    if "\n" in text and not newline_as_enter:
        raise ValueError(
            "type_text 收到含换行的文本。写聊天消息请用 insert_text（防 Enter 分段误发）；"
            "若确需逐字派发换行，请显式传 newline_as_enter=True。"
        )
    for ch in text:
        if ch == "\n":
            cdp.send("Input.dispatchKeyEvent", {
                "type": "keyDown", "key": "Enter", "code": "Enter",
                "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
            })
            cdp.send("Input.dispatchKeyEvent", {
                "type": "keyUp", "key": "Enter", "code": "Enter",
                "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
            })
        else:
            cdp.send("Input.dispatchKeyEvent", {
                "type": "keyDown", "text": ch, "unmodifiedText": ch, "key": ch,
            })
            cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": ch})
        time.sleep(random.uniform(min_delay, max_delay))


def human_scroll(cdp, x: float, y: float, total_dy: float, steps=None,
                 min_delay: float = 0.02, max_delay: float = 0.07) -> None:
    """平滑滚动：正 total_dy 向下滚动，负 total_dy 向上滚动。"""
    if steps is None:
        steps = max(3, int(abs(total_dy) / 120))
    for _ in range(steps):
        cdp.send("Input.dispatchMouseEvent", {
            "type": "mouseWheel", "x": x, "y": y,
            "deltaX": 0, "deltaY": total_dy / steps,
        })
        time.sleep(random.uniform(min_delay, max_delay))


def press_key(cdp, key: str, code=None, keycode=None, modifiers: int = 0) -> None:
    """modifiers: Alt=1, Ctrl=2, Meta=4, Shift=8。"""
    params = {"type": "keyDown", "key": key, "modifiers": modifiers}
    if code:
        params["code"] = code
    if keycode:
        params["windowsVirtualKeyCode"] = keycode
        params["nativeVirtualKeyCode"] = keycode
    cdp.send("Input.dispatchKeyEvent", params)
    up = dict(params)
    up["type"] = "keyUp"
    cdp.send("Input.dispatchKeyEvent", up)


def clear_field(cdp, platform: str = "") -> None:
    """跨平台全选并清空输入框：macOS 用 Meta+A (4)，Windows/Linux 用 Ctrl+A (2)。"""
    plat = platform or sys.platform
    mod = 4 if plat == "darwin" else 2
    press_key(cdp, "a", code="KeyA", keycode=65, modifiers=mod)
    time.sleep(random.uniform(0.05, 0.12))
    press_key(cdp, "Backspace", code="Backspace", keycode=8)
    time.sleep(random.uniform(0.05, 0.12))
    press_key(cdp, "Delete", code="Delete", keycode=46)
    time.sleep(random.uniform(0.05, 0.12))
