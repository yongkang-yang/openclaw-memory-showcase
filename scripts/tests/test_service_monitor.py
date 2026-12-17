import importlib.machinery, importlib.util, os, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
loader = importlib.machinery.SourceFileLoader("sm", str(HERE / "service-monitor"))
spec = importlib.util.spec_from_loader("sm", loader)
sm = importlib.util.module_from_spec(spec)
loader.exec_module(sm)

R_FAIL = [("vault", "x", False, "err")]
R_OK = [("vault", "x", True, "ok")]


class Step(unittest.TestCase):
    def test_one_failure_is_quiet(self):
        st = {}
        self.assertEqual(sm.step(st, R_FAIL, 1000), ([], []))

    def test_second_failure_alerts_once(self):
        st = {}
        sm.step(st, R_FAIL, 1000)
        a, r = sm.step(st, R_FAIL, 1300)
        self.assertEqual(len(a), 1)
        self.assertIn("连续 2 次", a[0])
        self.assertEqual(sm.step(st, R_FAIL, 1600), ([], []))

    def test_reminder_after_six_hours(self):
        st = {}
        sm.step(st, R_FAIL, 0); sm.step(st, R_FAIL, 300)
        a, _ = sm.step(st, R_FAIL, 300 + 6 * 3600)
        self.assertIn("仍未恢复", a[0])

    def test_recovery_only_after_alert(self):
        st = {}
        sm.step(st, R_FAIL, 0)
        self.assertEqual(sm.step(st, R_OK, 300), ([], []))
        sm.step(st, R_FAIL, 600); sm.step(st, R_FAIL, 900)
        _, r = sm.step(st, R_OK, 1500)
        self.assertIn("已恢复", r[0])
        self.assertEqual(st["vault"], {"fails": 0})

    def test_compose_header(self):
        m = sm.compose(["a", "b"], [])
        self.assertTrue(m[0].startswith("系统告警 · openclaw-host 监控 · 2 个服务故障"))


if __name__ == "__main__":
    unittest.main()
