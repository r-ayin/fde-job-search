"""核心模型、全国城市、薪资解析、防误杀匹配评分、文案占位符门禁与 SQLite 漏斗单测。"""

import json
import tempfile
import unittest
from pathlib import Path

from jobpilot import china_cities, config
from jobpilot.llm import matcher, writer
from jobpilot.models import CandidateProfile, normalize_job, parse_salary_monthly_k
from jobpilot.storage.store import JobStore


class NationwideCitiesAndSalaryTest(unittest.TestCase):
    def test_nationwide_cities_and_remote(self):
        self.assertEqual(china_cities.boss_city_code("北京"), "101010100")
        self.assertEqual(china_cities.boss_city_code("成都"), "101270100")
        self.assertEqual(china_cities.boss_city_code("深圳市"), "101280600")
        self.assertEqual(china_cities.boss_city_code("全国"), "100010000")
        self.assertTrue(china_cities.matches_target_cities(["成都市·高新区"], ["成都"]))
        self.assertFalse(china_cities.matches_target_cities(["上海市·浦东新区"], ["成都"], allow_remote=False))
        self.assertTrue(china_cities.matches_target_cities(["上海市"], ["成都"], allow_remote=True, jd_text="支持全国远程办公"))
        self.assertTrue(china_cities.matches_target_cities(["拉萨市"], ["全国"]))

    def test_all_industry_salary_formats(self):
        self.assertEqual(parse_salary_monthly_k("15-25K·14薪"), (15.0, 25.0))
        self.assertEqual(parse_salary_monthly_k("30-48万/年"), (25.0, 40.0))
        self.assertEqual(parse_salary_monthly_k("30-48万"), (25.0, 40.0))  # 裸万 >=10 视为年薪
        self.assertEqual(parse_salary_monthly_k("1.5-2.5万"), (15.0, 25.0))  # 裸万 <10 视为月薪
        self.assertEqual(parse_salary_monthly_k("1000-1500元/天"), (22.0, 33.0))  # 日薪优先于月薪
        self.assertEqual(parse_salary_monthly_k("8000-12000元/月"), (8.0, 12.0))
        self.assertEqual(parse_salary_monthly_k("面议"), (None, None))


class UniversalMatcherAndDisambiguationTest(unittest.TestCase):
    def test_no_false_positive_on_react_agent_java_or_negation(self):
        profile = CandidateProfile(
            target_cities=["成都"],
            target_roles=["AI应用工程师"],
            skills=["Python", "Agent", "RAG"],
            avoid_keywords=["react", "java", "kubernetes"],
            salary_min_k=20,
            salary_target_k=30,
        )
        job = normalize_job({
            "company": "星川智能",
            "title": "AI 应用工程师 35-50K",  # 高薪不应被扣分！
            "salary": "35-50K",
            "locations": ["成都市"],
            "jd": "负责 Python Agent 与 ReAct Agent 编排、RAG 检索和 JavaScript SDK 封装。不要求 Java 开发经验，无需 Kubernetes 运维。",
        })
        self.assertEqual(job.title, "AI 应用工程师")
        rep = matcher.rule_score_job(job, profile)
        self.assertGreaterEqual(rep["score"], 80)
        self.assertEqual(rep["grade"], "S")
        self.assertEqual(rep["gaps"], [])

    def test_non_tech_medical_industry_job_supported(self):
        profile = CandidateProfile(
            target_cities=["上海", "苏州"],
            target_roles=["临床研究项目经理", "CPM"],
            industries=["生物医药", "创新药"],
            skills=["临床试验", "GCP", "CRO"],
            salary_min_k=20,
            salary_target_k=30,
        )
        job = normalize_job({
            "company": "康宁生物医药",
            "title": "临床研究项目经理（CPM）",
            "salary": "30-45万/年",
            "locations": ["上海市"],
            "jd": "负责创新药临床试验多中心进度管理、GCP 质量控制与 CRO 协作。",
        })
        rep = matcher.rule_score_job(job, profile)
        self.assertGreaterEqual(rep["score"], 85)
        self.assertEqual(rep["grade"], "S")


class OutreachGuardAndStoreFunnelTest(unittest.TestCase):
    def test_placeholder_hard_gate_blocks_unsafe_messages(self):
        errs = config.validate_outreach_message("您好，我有<个人量化成果，已脱敏>，简历在 https://example.com/resume/")
        self.assertTrue(any("占位符" in e for e in errs))

        profile = CandidateProfile(
            highlights=["主导跨部门供应链数字化项目落地，交付周期缩短30%。"],
        )
        job = normalize_job({"company": "极光新能源", "title": "供应链产品经理"})
        msg, engine, errs2 = writer.generate_draft(job, profile, use_llm=False)
        self.assertEqual(engine, "template")
        self.assertEqual(errs2, [])
        self.assertIn("极光新能源" if "极光新能源" in msg else "供应链产品经理", msg)

    def test_store_preserves_sent_status_on_rescore(self):
        with tempfile.TemporaryDirectory() as td:
            store = JobStore(Path(td) / "jobs.db")
            store.upsert_many([{"eid": "abc123", "company": "测试科技", "title": "后端工程师", "salary": "20-30K"}])
            store.update_status("boss:abc123", "sent")
            store.update_match("boss:abc123", 88, "S", {"summary": "ok"})
            job = store.list_jobs()[0]
            self.assertEqual(job.status, "sent")  # 绝不回退为 scored 导致重复投递
            self.assertEqual(job.match_score, 88)
            csv_data = store.export_csv([job])
            self.assertTrue(csv_data.startswith(b"\xef\xbb\xbf"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
