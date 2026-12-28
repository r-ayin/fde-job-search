"""Fail-Closed 熔断器、WebSocket 分片帧重组、输入原语与 DOM 工具离线单测。"""

import tempfile
import unittest
from pathlib import Path

from jobpilot.browser.dom import decode_pua_salary
from jobpilot.browser.input_primitives import clear_field, type_text
from jobpilot.browser.pacing import Pacing, RiskCircuitBreaker, is_risk_signal
from jobpilot.browser.relay import ws_frame, ws_read_message
from jobpilot.outreach.sender import SafeSender, identity_ok, normalized_msg_len
from jobpilot.models import normalize_job


class FakeCDP:
    def __init__(self):
        self.calls = []

    def send(self, method, params=None):
        self.calls.append((method, params or {}))
        return {}


class PacingFailClosedTest(unittest.TestCase):
    def test_corrupted_state_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            pfile = Path(td) / "pacing_state.json"
            pfile.write_text("{corrupted json", encoding="utf-8")
            p = Pacing(state_file=pfile)
            self.assertIsNotNone(p.tripped)
            with self.assertRaises(RiskCircuitBreaker):
                p.check_before_round(3)

    def test_atomic_save_and_trip_persists(self):
        with tempfile.TemporaryDirectory() as td:
            pfile = Path(td) / "pacing_state.json"
            p = Pacing(state_file=pfile, batch_cap=5, daily_cap=10)
            self.assertEqual(p.check_before_round(8), 5)
            p.record_success()
            p.trip("captcha")
            p2 = Pacing(state_file=pfile)
            self.assertEqual(p2.sent_today, 1)
            self.assertEqual(p2.tripped, "captcha")
            with self.assertRaises(RiskCircuitBreaker):
                p2.check_before_round(1)
            p2.reset_trip()
            self.assertEqual(p2.check_before_round(2), 2)

    def test_risk_signal_detection(self):
        self.assertIsNotNone(is_risk_signal("https://www.zhipin.com/web/passport/zp/verify"))
        self.assertIsNotNone(is_risk_signal('{"code": 37, "message": "异常"}'))
        self.assertIsNone(is_risk_signal("正常岗位详情页面"))


class RelayAndPrimitivesTest(unittest.TestCase):
    def test_websocket_fragmented_frame_reassembly(self):
        """验证 >64KB 截图等分片 WebSocket 消息（含中间插队 ping）完整重组。"""
        f1 = ws_frame(b'{"id":1,"result":', opcode=0x1, fin=False)
        f_ping = ws_frame(b"hb", opcode=0x9, fin=True)
        f2 = ws_frame(b'{"data":"' + b"A" * 70000 + b'"}}', opcode=0x0, fin=True)
        stream = bytearray(f1 + f_ping + f2)
        pongs = []

        def recv_fn(n):
            chunk = bytes(stream[:n])
            del stream[:n]
            return chunk

        buf = bytearray()
        opcode, payload = ws_read_message(recv_fn, buf, on_ping=lambda p: pongs.append(p))
        self.assertEqual(opcode, 0x1)
        self.assertEqual(pongs, [b"hb"])
        self.assertIn(b"A" * 70000, payload)

    def test_type_text_newline_guard_and_explicit_override(self):
        cdp = FakeCDP()
        with self.assertRaises(ValueError):
            type_text(cdp, "line1\nline2", min_delay=0.0, max_delay=0.0)
        type_text(cdp, "a\nb", min_delay=0.0, max_delay=0.0, newline_as_enter=True)
        keys = [p.get("key") for m, p in cdp.calls if m == "Input.dispatchKeyEvent" and p.get("type") == "keyDown"]
        self.assertEqual(keys, ["a", "Enter", "b"])

    def test_clear_field_cross_platform_modifier(self):
        cdp_mac = FakeCDP()
        clear_field(cdp_mac, platform="darwin")
        self.assertEqual(cdp_mac.calls[0][1]["modifiers"], 4)  # Meta+A

        cdp_lin = FakeCDP()
        clear_field(cdp_lin, platform="linux")
        self.assertEqual(cdp_lin.calls[0][1]["modifiers"], 2)  # Ctrl+A

    def test_decode_pua_salary(self):
        encoded = chr(0xE031 + 1) + chr(0xE031 + 5) + "-" + chr(0xE031 + 2) + chr(0xE031 + 8) + "K"
        self.assertEqual(decode_pua_salary(encoded), "15-28K")

    def test_safe_sender_default_dry_run_and_company_identity(self):
        job = normalize_job({"eid": "xyz", "company": "星川智能", "title": "后端工程师"})
        sender = SafeSender(cdp=None)  # 默认 dry_run=True
        ok, note = sender.send_job(job, "您好，我有3年Python后端研发与高并发架构落地经验，期待与您沟通。")
        self.assertTrue(ok)
        self.assertIn("[dry-run]", note)
        self.assertTrue(identity_ok("王女士 / 星川智能 / 招聘经理", job.company, job.hr))
        self.assertEqual(normalized_msg_len("a\r\nb \n c"), normalized_msg_len("a\nb\nc"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
