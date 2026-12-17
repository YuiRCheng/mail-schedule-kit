# -*- coding: utf-8 -*-
"""基础单元测试：python -m unittest discover tests"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("MAILSCHEDULE_HOME", os.path.join(os.environ.get("TEMP", "."), "ms_unittest_home"))

from mailctl import config, pipeline, report  # noqa: E402


class TestConfig(unittest.TestCase):
    def test_defaults_and_roundtrip(self):
        cfg = config.load_config()
        self.assertIn("ai", cfg)
        cfg["ai"]["api_key"] = "test-key"
        config.save_config(cfg)
        cfg2 = config.load_config()
        self.assertEqual(cfg2["ai"]["api_key"], "test-key")
        self.assertFalse(config.config_status(cfg2)["all"])


class TestPipelineHelpers(unittest.TestCase):
    def test_category_norm(self):
        self.assertEqual(pipeline._norm_category("可报名"), "可报名")
        self.assertEqual(pipeline._norm_category("广告邮件"), "广告")
        self.assertEqual(pipeline._norm_category("未知类型"), "行政通知")

    def test_when_norm(self):
        self.assertEqual(pipeline._norm_when("2026-09-21T14:30"), "2026-09-21 14:30")
        self.assertEqual(pipeline._norm_when("2026-09-21"), "2026-09-21")
        self.assertEqual(pipeline._norm_when("明天"), "")

    def test_clip_body(self):
        body = "A" * 15000 + "尾部链接"
        out = pipeline._clip_body(body)
        self.assertIn("中略", out)
        self.assertTrue(out.endswith("尾部链接"))

    def test_topic_norm(self):
        self.assertEqual(pipeline._norm_topic("秋招·求职"), "秋招·求职")
        self.assertEqual(pipeline._norm_topic("xxx"), "其他")

    def test_lawlib_parse(self):
        text = ("Library = Main Library\nFacility Type = Study Table\n"
                "Facility = Study Table R12\nDate = 2026-12-15 (Tue)\nSession = 13:00 - 18:00")
        law = pipeline.parse_lawlib(text)
        self.assertIsNotNone(law)
        self.assertEqual(law["start"], "2026-12-15 13:00")
        self.assertEqual(law["end"], "2026-12-15 18:00")
        self.assertIsNone(pipeline.parse_lawlib("hello"))


class TestReportFilter(unittest.TestCase):
    def test_filter_group(self):
        self.assertEqual(report.filter_group("岗位", ""), "秋招·求职")
        self.assertEqual(report.filter_group("活动", "讲座·培训"), "讲座·培训")
        self.assertIn(report.filter_group(None, "x"), report.TOPIC_ORDER)


if __name__ == "__main__":
    unittest.main()
