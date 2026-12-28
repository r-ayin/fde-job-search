"""反风控节奏层与 Fail-Closed 熔断器（原子落盘 + 动态切日 + 损坏绝不放行）。"""

import json
import os
import random
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..config import PACING_STATE_PATH

BATCH_CAP = 5
INTERVAL_MIN = 25.0
INTERVAL_MAX = 70.0
VERIFY_EVERY = 3
DAILY_CAP = 30

RISK_MARKERS = [
    "安全验证", "人机验证", "异常验证", "操作频繁", "访问异常",
    "存在异常", "已被禁止", "账户异常", "环境异常", "请完成验证",
]
RISK_CODES = {"36", "37"}
RISK_URLS = ["/passport/zp/verify", "verify.html", "/web/passport", "/captcha"]


def is_risk_signal(*texts) -> Optional[str]:
    for t in texts:
        if not t:
            continue
        s = str(t)
        for m in RISK_MARKERS:
            if m in s:
                return m
        for u in RISK_URLS:
            if u in s:
                return f"verify_url:{u}"
        compact = s.replace(" ", "")
        for c in RISK_CODES:
            if f'"code":{c}' in compact or f"code:{c}" in compact:
                return f"code:{c}"
    return None


class RiskCircuitBreaker(Exception):
    """触发风控熔断或状态异常（Fail-Closed）。"""


class Pacing:
    """发送/采集频率控制器。

    安全设计（盲审 P0 修复）：
      1. 原子落盘（同目录临时文件 + os.replace），防止中断写入破坏状态；
      2. Fail-Closed：若状态文件存在但损坏无法解析，自动置为 tripped 拒绝放行，绝不静默归零；
      3. 动态切日：每次门禁/记录前重新计算日期，跨午夜常驻运行自动重置当日计数（同时保留未解除的熔断）。
    """

    def __init__(self, state_file=None, batch_cap: int = BATCH_CAP,
                 interval_min: float = INTERVAL_MIN, interval_max: float = INTERVAL_MAX,
                 daily_cap: int = DAILY_CAP, verify_every: int = VERIFY_EVERY):
        self.state_file = Path(state_file) if state_file else PACING_STATE_PATH
        self.batch_cap = int(batch_cap)
        self.interval_min = float(interval_min)
        self.interval_max = float(interval_max)
        self.daily_cap = int(daily_cap)
        self.verify_every = int(verify_every)
        self.date = self._today()
        self.sent_today = 0
        self.tripped: Optional[str] = None
        self.load()

    @staticmethod
    def _today() -> str:
        return datetime.now().strftime("%Y-%m-%d")

    def _roll_day_if_needed(self) -> None:
        now_day = self._today()
        if self.date != now_day:
            self.date = now_day
            self.sent_today = 0
            # 注意：跨天不自动解除人工确认前的熔断标记！

    def load(self) -> None:
        self._roll_day_if_needed()
        if not self.state_file.exists():
            return
        try:
            raw = self.state_file.read_text(encoding="utf-8")
            d = json.loads(raw)
            if not isinstance(d, dict):
                raise ValueError("状态文件顶层不是 JSON 对象")
        except Exception as e:
            # Fail-Closed：绝不静默忽略损坏的熔断文件！
            self.tripped = f"state_corrupted({type(e).__name__}): 请人工检查并确认后执行 reset"
            return
        if d.get("date") == self.date:
            self.sent_today = int(d.get("sent", 0))
        else:
            self.sent_today = 0
        if d.get("tripped"):
            self.tripped = str(d["tripped"])

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"date": self.date, "sent": self.sent_today, "tripped": self.tripped, "updated": time.time()},
            ensure_ascii=False, indent=2,
        ) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".pacing_", suffix=".tmp", dir=str(self.state_file.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, self.state_file)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def check_before_round(self, planned: int) -> int:
        self._roll_day_if_needed()
        if self.tripped:
            raise RiskCircuitBreaker(
                f"当前处于熔断状态（{self.tripped}），需人工确认账号安全后重置 {self.state_file} 才能继续"
            )
        if self.sent_today >= self.daily_cap:
            raise RiskCircuitBreaker(
                f"今日已达上限 {self.daily_cap} 条（已发 {self.sent_today}），停止发送"
            )
        allow = min(int(planned), self.batch_cap, self.daily_cap - self.sent_today)
        return max(0, allow)

    def wait_between(self, index: int, total: int) -> float:
        if index >= total - 1:
            return 0.0
        d = random.uniform(self.interval_min, self.interval_max)
        print(f"[pacing] 间隔等待 {d:.1f}s（{self.interval_min:.0f}~{self.interval_max:.0f}s 随机）", flush=True)
        time.sleep(d)
        return d

    def should_verify(self, index: int) -> bool:
        return (index + 1) % self.verify_every == 0

    def record_success(self) -> None:
        self._roll_day_if_needed()
        self.sent_today += 1
        self._save()

    def trip(self, reason) -> None:
        self.tripped = str(reason)
        self._save()
        print(f"[pacing] ⛔ 熔断：{reason}", flush=True)

    def reset_trip(self) -> None:
        self._roll_day_if_needed()
        self.tripped = None
        self._save()


def human_delay(base: float = 0.8, jitter: float = 0.5) -> None:
    time.sleep(max(0.05, base + random.uniform(-jitter, jitter)))
