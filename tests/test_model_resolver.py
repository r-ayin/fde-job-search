"""Agent 自动模型匹配与双能力（JD/简历分析 + 视觉多模态）实测单测。"""

import tempfile
import unittest
from pathlib import Path

from jobpilot.llm import resolver


class AgentModelResolverTest(unittest.TestCase):
    def test_claude_auth_token_uses_bearer_and_agent_priority(self):
        env = {
            "CLAUDECODE": "1",
            "ANTHROPIC_AUTH_TOKEN": "tok-claude-bearer",
            "OPENAI_API_KEY": "sk-openai",
        }
        disc = resolver.discover_candidates(env=env, include_local_probe=False)
        self.assertEqual(disc["agent"], "claude-code")
        first = disc["analysis_candidates"][0]
        self.assertEqual(first["name"], "anthropic")
        self.assertEqual(first["auth_style"], "bearer")

    def test_deepseek_plus_gemini_split_routing_and_live_probes(self):
        env = {
            "DSH_SESSION": "1",
            "DEEPSEEK_API_KEY": "sk-ds-secret",
            "GEMINI_API_KEY": "gm-secret-key",
        }

        def fake_caller(cand, prompt, images=None, **kwargs):
            if images:
                return {
                    "text": '{"top_color":"red","bottom_color":"blue","has_captcha_or_dialog":false,"summary":"红蓝测试图"}',
                    "model": cand["model"],
                    "latency_ms": 28,
                }
            return {
                "text": '{"score":88,"grade":"S","requires_java":false,"requires_frontend_react":false,"matched_evidence":["Python Agent"],"gaps":[]}',
                "model": cand["model"],
                "latency_ms": 31,
            }

        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "model_config.json"
            report = resolver.auto_match_and_verify(
                env=env, caller=fake_caller, include_local_probe=False,
                verify_live=True, save=True, config_path=cfg,
            )
            self.assertEqual(report["agent"], "dsh")
            self.assertTrue(report["ready_for_analysis"])
            self.assertTrue(report["ready_for_vision"])
            self.assertEqual(report["selected_analysis"]["name"], "deepseek")
            self.assertEqual(report["selected_vision"]["name"], "gemini")
            saved_raw = cfg.read_text(encoding="utf-8")
            self.assertNotIn("sk-ds-secret", saved_raw)
            self.assertNotIn("gm-secret-key", saved_raw)

    def test_analysis_probe_catches_negation_and_react_mistakes(self):
        cand = resolver.make_candidate("weak-llm", "openai", "https://api.example.com/v1", "weak", api_key="k")
        bad_caller = lambda *a, **kw: {
            "text": '{"score":40,"grade":"C","requires_java":true,"requires_frontend_react":true}',
            "model": "weak",
            "latency_ms": 15,
        }
        res = resolver.probe_analysis_capability(cand, caller=bad_caller)
        self.assertFalse(res["ok"])
        self.assertFalse(res["checks"]["negation_understood"])
        self.assertFalse(res["checks"]["react_disambiguated"])

    def test_custom_ark_endpoint_included_for_vision_probe(self):
        env = {"ARK_API_KEY": "ark-k", "ARK_MODEL": "ep-20261201-custom"}
        disc = resolver.discover_candidates(env=env, include_local_probe=False)
        self.assertEqual(len(disc["vision_candidates"]), 1)
        self.assertEqual(disc["vision_candidates"][0]["model"], "ep-20261201-custom")


if __name__ == "__main__":
    unittest.main(verbosity=2)
