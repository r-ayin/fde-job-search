"""岗位卡片视觉解析（保留 OCR 轻量兜底并修复滚轮方向反转 Bug）。"""

import re
from typing import Dict, List

RE_SALARY = re.compile(r"(\d+\s*-\s*\d+\s*[Kk千]|\d+\s*-\s*\d+\s*元|\d+\s*-\s*\d+\s*万|面议)")
BTN_TEXTS = {"立即沟通", "继续沟通", "已沟通"}
RE_META = re.compile(r"(经验|应届|\d+\s*-\s*\d+年|不限)")


def _looks_like_title(t: str) -> bool:
    if not t or len(t) < 2 or len(t) > 45:
        return False
    if "招聘" in t or RE_SALARY.search(t):
        return False
    if RE_META.search(t) and len(t) < 20:
        return False
    if re.match(r"^[\d\s\-.,%Kk千万元/]+$", t):
        return False
    return bool(re.search(r"[A-Za-z\u4e00-\u9fff]", t))


def parse_job_cards(blocks) -> List[Dict]:
    """从 OCR TextBlock 列表按按钮几何分区解析岗位卡片。"""
    btns = sorted([b for b in blocks if b.text.strip() in BTN_TEXTS], key=lambda b: b.cy)
    cards = []
    for k, btn in enumerate(btns):
        lo = btns[k - 1].cy if k > 0 else float("-inf")
        hi = btn.cy
        region = [b for b in blocks if lo < b.cy <= hi and b.text.strip() not in BTN_TEXTS]
        card = {"button": btn.text.strip(), "button_y": btn.cy, "button_x": btn.cx}
        for b in region:
            t = b.text.strip()
            m = RE_SALARY.search(t)
            if m and not card.get("salary"):
                card["salary"] = m.group(1)
                continue
            if "·招聘" in t and not card.get("company"):
                card["company"] = t.split("·")[0].strip()
                continue
            if RE_META.search(t) and not card.get("meta"):
                card["meta"] = t
                continue
            if _looks_like_title(t) and not card.get("title"):
                card["title"] = t
        cards.append(card)
    cards.sort(key=lambda c: c["button_y"])
    return cards


def dedupe_cards(cards: List[Dict]) -> List[Dict]:
    seen, out = set(), []
    for c in cards:
        key = (c.get("title"), c.get("company"))
        if key == (None, None) or key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def scroll_down_screen(cdp, x: float, y: float, scroll_dy: float = 700.0) -> None:
    """向下滚动一屏（修复旧版传负值 -scroll_dy 导致向上滚的 Bug：CDP mouseWheel 正 deltaY 为向下）。"""
    from ..browser.input_primitives import human_scroll
    human_scroll(cdp, x, y, abs(scroll_dy))
