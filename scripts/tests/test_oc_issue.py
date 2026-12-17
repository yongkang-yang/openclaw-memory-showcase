import importlib.machinery
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("oc_issue", str(HERE.parent / "oc-issue"))
spec = importlib.util.spec_from_loader("oc_issue", loader)
oc = importlib.util.module_from_spec(spec)
loader.exec_module(oc)

BODY = "\n\n".join(f"## {s}\n\n内容 {s}" for s in oc.SECTIONS)


class Redact(unittest.TestCase):
    def test_masks_known_secrets(self):
        samples = [
            "sk-" + "a" * 30, "ghp_" + "b" * 30, "gho_" + "c" * 30, "AKIA" + "D" * 16,
            "123456789:AA" + "e" * 33, "Authorization: Bearer abcdefghijklmnop1234",
            "api_key=abcdef123456", "password: hunter2hunter2",
            'password="hunter2hunter2"', '"api_key": "1234567890ab"', "ghr_" + "f" * 30,
            "-----BEGIN RSA " + "PRIVATE KEY-----\nxyz\n-----END RSA " + "PRIVATE KEY-----",
        ]
        for s in samples:
            self.assertIn("[已隐去]", oc.redact(f"x {s} y"), s)

    def test_leaves_normal_text(self):
        text = "elon-musk-says-something-very-long-slug token 过期 job=market-news"
        self.assertEqual(oc.redact(text), text)


class Sections(unittest.TestCase):
    def test_complete_body_passes(self):
        oc.check_sections(BODY)

    def test_missing_section_exits(self):
        with self.assertRaises(SystemExit):
            oc.check_sections(BODY.replace("## 影响", "## 别的"))


class New(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        oc.STATE = Path(self.tmp.name) / "state" / "oc-issue.json"
        self.body = Path(self.tmp.name) / "body.md"
        self.body.write_text("<!-- hint -->\n" + BODY + "\ntoken=supersecretvalue", encoding="utf-8")
        self.calls = []
        self.existing = []

        def fake_gh(*args, input_text=None):
            self.calls.append((args, input_text))
            if args[:2] == ("issue", "list"):
                return json.dumps(self.existing)
            if args[:2] == ("issue", "create"):
                return "https://github.com/x/y/issues/7\n"
            return ""

        self.p1 = mock.patch.object(oc, "gh", side_effect=fake_gh)
        self.p2 = mock.patch.object(oc, "openclaw_version", return_value="OpenClaw test")
        self.p1.start(); self.p2.start()

    def tearDown(self):
        self.p1.stop(); self.p2.stop(); self.tmp.cleanup()

    def run_new(self, title="[cron] market-news 连续失败"):
        oc.main(["new", "--bot", "harold", "--title", title, "--area", "cron",
                 "--severity", "medium", "--file", str(self.body)])

    def test_creates_with_labels_and_redacted_body(self):
        self.run_new()
        args, body = self.calls[-1]
        self.assertEqual(args[:2], ("issue", "create"))
        for label in ("openclaw", "bot:harold", "area:cron", "sev:medium", "source:auto"):
            self.assertIn(label, args)
        self.assertNotIn("supersecretvalue", body)
        self.assertNotIn("hint", body)
        self.assertIn("## 环境", body)

    def test_same_title_becomes_comment(self):
        self.existing = [{"number": 3, "title": "[cron]  market-news 连续失败", "url": "u"}]
        self.run_new()
        args, body = self.calls[-1]
        self.assertEqual(args[:3], ("issue", "comment", "3"))
        self.assertIn("再次出现", body)
        self.assertFalse(oc.STATE.exists())

    def test_failed_create_keeps_quota(self):
        with mock.patch.object(oc, "gh", side_effect=SystemExit("gh 失败")):
            with self.assertRaises(SystemExit):
                self.run_new()
        self.assertFalse(oc.STATE.exists())

    def test_template_strips_frontmatter(self):
        tpl = Path(self.tmp.name) / "t.md"
        tpl.write_text("---\nname: x\n---\n\n## 概要\n\n---\n", encoding="utf-8")
        with mock.patch.object(oc, "TEMPLATE", tpl), mock.patch("builtins.print") as pr:
            oc.main(["template"])
        self.assertEqual(pr.call_args[0][0], "## 概要\n\n---")

    def test_daily_cap(self):
        for i in range(oc.MAX_NEW_PER_DAY):
            self.run_new(f"[cron] 问题编号 {i}")
        with self.assertRaises(SystemExit):
            self.run_new("[cron] 再多一个问题")


if __name__ == "__main__":
    unittest.main()
