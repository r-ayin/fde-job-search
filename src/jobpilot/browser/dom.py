"""零网络请求 DOM 工具 + PUA 字体反爬薪资解码器。"""

import json
import time


def decode_pua_salary(text: str) -> str:
    """解码招聘平台自定义字体 PUA 私有区数字（0xE031..0xE03A → '0'..'9'）。"""
    if not text:
        return text
    out = []
    for ch in text:
        o = ord(ch)
        if 0xE031 <= o <= 0xE03A:
            out.append(str(o - 0xE031))
        else:
            out.append(ch)
    return "".join(out)


def _eval(cdp, expr: str):
    r = cdp.send("Runtime.evaluate", {
        "expression": expr, "returnByValue": True, "awaitPromise": True,
    })
    if r.get("exceptionDetails"):
        return None
    return r.get("result", {}).get("value")


JS_FIND_BY_TEXT = r"""
(() => {
  const want = %s;
  const scope = %s;
  const root = scope ? document.querySelector(scope) : document;
  if (!root) return null;
  const els = [...root.querySelectorAll('a,button,div,span,li')];
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const w = norm(want);
  const hit = els.filter(e => norm(e.innerText) === w);
  if (!hit.length) return null;
  const visible = hit.filter(e => {
    const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  });
  if (!visible.length) return null;
  let target = visible[visible.length - 1];
  for (const e of visible) {
    const descendant = visible.some(o => o !== e && e.contains(o));
    if (!descendant) { target = e; break; }
  }
  target.scrollIntoView({block: 'center'});
  const r = target.getBoundingClientRect();
  if (r.width === 0 || r.height === 0) return null;
  return JSON.stringify({
    x: r.x + r.width / 2, y: r.y + r.height / 2,
    w: r.width, h: r.height, text: norm(target.innerText),
    cls: (target.className || '').toString().slice(0, 60)
  });
})()
"""

JS_RECT_BY_SELECTOR = r"""
(() => {
  const el = document.querySelector(%s);
  if (!el) return null;
  el.scrollIntoView({block: 'center'});
  const r = el.getBoundingClientRect();
  if (r.width === 0 || r.height === 0) return null;
  return JSON.stringify({
    x: r.x + r.width / 2, y: r.y + r.height / 2,
    w: r.width, h: r.height,
    text: (el.innerText || '').trim().slice(0, 120)
  });
})()
"""

JS_JOB_CARDS = r"""
(() => {
  const cards = [];
  const boxes = [...document.querySelectorAll('li.job-card-box')];
  for (const li of boxes) {
    const a = li.querySelector('a.job-name');
    if (!a) continue;
    const href = a.getAttribute('href') || '';
    const m = href.match(/job_detail\/([^.?]+)/);
    if (!m) continue;
    const q = s => { const e = li.querySelector(s); return e ? e.innerText.trim() : ''; };
    const linkRect = a.getBoundingClientRect();
    cards.push({
      eid: m[1],
      title: q('a.job-name'),
      salaryRaw: q('.job-salary'),
      company: q('.company-name') || q('.boss-name'),
      tags: [...li.querySelectorAll('.tag-list li')].map(e => e.innerText.trim()).filter(Boolean),
      location: q('.company-location'),
      x: linkRect.x + linkRect.width / 2,
      y: linkRect.y + linkRect.height / 2
    });
  }
  return JSON.stringify({
    url: location.href,
    n: cards.length,
    hasNoMore: (document.body.innerText || '').indexOf('没有更多') >= 0,
    cards: cards
  });
})()
"""


def find_by_text(cdp, text: str, scope=None):
    expr = JS_FIND_BY_TEXT % (json.dumps(text, ensure_ascii=False), json.dumps(scope) if scope else "null")
    raw = _eval(cdp, expr)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def find_by_selector(cdp, selector: str):
    raw = _eval(cdp, JS_RECT_BY_SELECTOR % json.dumps(selector))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def read_text(cdp, selector: str):
    return _eval(cdp, f"((el) => el ? (el.innerText || '').trim() : null)(document.querySelector({json.dumps(selector)}))")


def read_job_cards(cdp):
    raw = _eval(cdp, JS_JOB_CARDS)
    if not raw:
        return None
    try:
        d = json.loads(raw)
    except Exception:
        return None
    for c in d.get("cards") or []:
        c["salary"] = decode_pua_salary(c.pop("salaryRaw", "") or "")
    return d


def scroll_to_bottom(cdp, rounds: int = 8, wait: float = 1.2):
    before = _eval(cdp, "document.querySelectorAll('li.job-card-box').length")
    for _ in range(rounds):
        cdp.send("Runtime.evaluate", {"expression": "window.scrollTo(0, document.documentElement.scrollHeight)"})
        time.sleep(wait)
        if _eval(cdp, "(document.body.innerText||'').indexOf('没有更多')>=0"):
            break
    after = _eval(cdp, "document.querySelectorAll('li.job-card-box').length")
    return before, after
