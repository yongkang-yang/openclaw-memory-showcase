"""Offline unit tests for scripts/agent-guard."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_LOADER = importlib.machinery.SourceFileLoader("agent_guard", str(SCRIPTS / "agent-guard"))
_SPEC = importlib.util.spec_from_loader(_LOADER.name, _LOADER)
ag = importlib.util.module_from_spec(_SPEC)
_LOADER.exec_module(ag)


class _DummyLock:
    def close(self):
        pass


class AgentGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.oc = self.root / ".openclaw"
        self.state_file = self.root / "state" / "agent-guard.json"
        self.lock_file = self.root / "state" / "agent-guard.lock"
        self.log_file = self.root / "logs" / "agent-guard.log"
        self.backups_dir = self.root / "repair-backups"

        for attr, val in (
            ("HOME", self.root),
            ("OC", self.oc),
            ("STATE_FILE", self.state_file),
            ("LOCK_FILE", self.lock_file),
            ("LOG", self.log_file),
            ("BACKUPS", self.backups_dir),
        ):
            p = patch.object(ag, attr, val)
            p.start()
            self.addCleanup(p.stop)

    def _write_state(self, data):
        ag.c.save(self.state_file, data)

    def _read_state(self):
        return ag.c.load(self.state_file, {})

    # 1. check()
    def test_check_gateway_not_active(self):
        with (
            patch.object(ag, "gateway_started_at", return_value=None),
            patch.object(ag, "unit_state", return_value="inactive"),
            patch.object(ag, "agents_now") as m_agents,
        ):
            st = ag.check()
        self.assertEqual(st["gateway"], "inactive")
        self.assertEqual(st["agents"], {})
        self.assertEqual(st["down"], [])
        self.assertEqual(st["preparing"], [])
        m_agents.assert_not_called()

    def test_check_all_agents_up_skips_degraded_logged(self):
        agents = {
            "root": {"sessions": 3, "path": None},
            "sameen": {"sessions": 1, "path": None},
        }
        with (
            patch.object(ag, "gateway_started_at", return_value=900.0),
            patch.object(ag, "unit_state", return_value="active"),
            patch.object(ag, "agents_now", return_value=agents),
            patch.object(ag, "degraded_logged") as m_deg,
            patch.object(ag.time, "time", return_value=1000.0),
        ):
            st = ag.check()
        self.assertEqual(st["agents"], {"root": 3, "sameen": 1})
        self.assertEqual(st["down"], [])
        self.assertEqual(st["preparing"], [])
        m_deg.assert_not_called()

    def test_check_zero_sessions_with_data_logged_degraded_is_down(self):
        agents = {
            "root": {"sessions": 2, "path": None},
            "sameen": {"sessions": 0, "path": None},
        }
        with (
            patch.object(ag, "gateway_started_at", return_value=900.0),
            patch.object(ag, "unit_state", return_value="active"),
            patch.object(ag, "agents_now", return_value=agents),
            patch.object(ag, "has_data", side_effect=lambda a, p=None: a == "sameen"),
            patch.object(ag, "degraded_logged", return_value={"sameen"}),
            patch.object(ag.time, "time", return_value=1000.0),
        ):
            st = ag.check()
        self.assertEqual(st["down"], ["sameen"])
        self.assertEqual(st["preparing"], [])

    def test_check_zero_sessions_not_logged_preparing_then_down_by_uptime(self):
        agents = {"harold": {"sessions": 0, "path": None}}
        with (
            patch.object(ag, "gateway_started_at", return_value=1000.0),
            patch.object(ag, "unit_state", return_value="active"),
            patch.object(ag, "agents_now", return_value=agents),
            patch.object(ag, "has_data", return_value=True),
            patch.object(ag, "degraded_logged", return_value=set()),
            patch.object(ag.time, "time", return_value=1000.0 + 3 * 60),
        ):
            st_prep = ag.check()
        self.assertEqual(st_prep["preparing"], ["harold"])
        self.assertEqual(st_prep["down"], [])

        with (
            patch.object(ag, "gateway_started_at", return_value=1000.0),
            patch.object(ag, "unit_state", return_value="active"),
            patch.object(ag, "agents_now", return_value=agents),
            patch.object(ag, "has_data", return_value=True),
            patch.object(ag, "degraded_logged", return_value=set()),
            patch.object(ag.time, "time", return_value=1000.0 + 13 * 60),
        ):
            st_down = ag.check()
        self.assertEqual(st_down["down"], ["harold"])
        self.assertEqual(st_down["preparing"], [])

    def test_check_zero_sessions_without_data_ignored(self):
        agents = {"fusco": {"sessions": 0, "path": None}}
        with (
            patch.object(ag, "gateway_started_at", return_value=1000.0),
            patch.object(ag, "unit_state", return_value="active"),
            patch.object(ag, "agents_now", return_value=agents),
            patch.object(ag, "has_data", return_value=False),
            patch.object(ag, "degraded_logged") as m_deg,
            patch.object(ag.time, "time", return_value=1000.0 + 15 * 60),
        ):
            st = ag.check()
        self.assertEqual(st["down"], [])
        self.assertEqual(st["preparing"], [])
        m_deg.assert_not_called()

    # 2. wait_agents()
    def test_wait_agents_preparing_then_all_up(self):
        seq = [
            {"agents": {"root": 0}, "down": [], "preparing": ["root"]},
            {"agents": {"root": 2}, "down": [], "preparing": []},
        ]
        with (
            patch.object(ag, "check", side_effect=seq),
            patch.object(ag.time, "sleep") as m_sleep,
            patch.object(ag.time, "time", return_value=1000.0),
        ):
            st, ok = ag.wait_agents(limit=600)
        self.assertTrue(ok)
        self.assertEqual(st["agents"], {"root": 2})
        m_sleep.assert_called_once_with(15)

    def test_wait_agents_preparing_then_down_only(self):
        seq = [
            {"agents": {"root": 0}, "down": [], "preparing": ["root"]},
            {"agents": {"root": 0}, "down": ["root"], "preparing": []},
        ]
        with (
            patch.object(ag, "check", side_effect=seq),
            patch.object(ag.time, "sleep"),
            patch.object(ag.time, "time", return_value=1000.0),
        ):
            st, ok = ag.wait_agents(limit=600)
        self.assertFalse(ok)
        self.assertEqual(st["down"], ["root"])

    def test_wait_agents_timeout_merges_preparing_into_down(self):
        seq = [
            {"agents": {"root": 0, "reese": 0}, "down": ["reese"], "preparing": ["root"]},
            {"agents": {"root": 0, "reese": 0}, "down": ["reese"], "preparing": ["root"]},
        ]
        with (
            patch.object(ag, "check", side_effect=seq),
            patch.object(ag.time, "sleep"),
            patch.object(ag.time, "time", side_effect=[1000.0, 1005.0, 1700.0]),
        ):
            st, ok = ag.wait_agents(limit=600)
        self.assertFalse(ok)
        self.assertEqual(st["down"], ["reese", "root"])

    # 3. cmd_watch()
    def test_cmd_watch_skips_when_maint_activating_or_doctor_running(self):
        with (
            patch.object(ag, "unit_state", return_value="activating"),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "check") as m_check,
        ):
            rc = ag.cmd_watch(types.SimpleNamespace())
        self.assertEqual(rc, 0)
        m_check.assert_not_called()

        with (
            patch.object(ag, "unit_state", return_value="inactive"),
            patch.object(ag, "doctor_running", return_value=True),
            patch.object(ag, "check") as m_check,
        ):
            rc = ag.cmd_watch(types.SimpleNamespace())
        self.assertEqual(rc, 0)
        m_check.assert_not_called()

    def test_cmd_watch_skips_when_uptime_under_5_min(self):
        with (
            patch.object(ag, "unit_state", side_effect=["inactive", "active"]),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "gateway_started_at", return_value=1000.0),
            patch.object(ag.time, "time", return_value=1000.0 + 4 * 60),
            patch.object(ag, "check") as m_check,
        ):
            rc = ag.cmd_watch(types.SimpleNamespace())
        self.assertEqual(rc, 0)
        m_check.assert_not_called()

    def test_cmd_watch_gateway_down_lifecycle_and_recovery(self):
        t0 = 10_000.0
        with (
            patch.object(ag, "unit_state", side_effect=["inactive", "inactive"]),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "notify") as m_notify,
            patch.object(ag.time, "time", return_value=t0),
        ):
            ag.cmd_watch(types.SimpleNamespace())
        m_notify.assert_not_called()
        s = self._read_state()
        self.assertEqual(s["gateway_down_since"], t0)
        self.assertNotIn("gateway_down_told", s)

        # 16 minutes later -> notifies once
        with (
            patch.object(ag, "unit_state", side_effect=["inactive", "inactive"]),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "notify", return_value=True) as m_notify,
            patch.object(ag.time, "time", return_value=t0 + 16 * 60),
        ):
            ag.cmd_watch(types.SimpleNamespace())
        m_notify.assert_called_once()
        self.assertTrue(self._read_state()["gateway_down_told"])

        # Third call -> does not notify again
        with (
            patch.object(ag, "unit_state", side_effect=["inactive", "inactive"]),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "notify") as m_notify,
            patch.object(ag.time, "time", return_value=t0 + 25 * 60),
        ):
            ag.cmd_watch(types.SimpleNamespace())
        m_notify.assert_not_called()

        # Gateway active again -> keys removed
        with (
            patch.object(ag, "unit_state", side_effect=["inactive", "active"]),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "gateway_started_at", return_value=t0 + 26 * 60),
            patch.object(ag.time, "time", return_value=t0 + 27 * 60),
        ):
            ag.cmd_watch(types.SimpleNamespace())
        s = self._read_state()
        self.assertNotIn("gateway_down_since", s)
        self.assertNotIn("gateway_down_told", s)

    def test_cmd_watch_repairs_when_down_and_no_prior_repairs(self):
        started = 1_700_000_000.0
        now = started + 10 * 60
        st = {"agents": {"root": 0}, "down": ["root"], "preparing": [], "uptime_s": 600}
        with (
            patch.object(ag, "unit_state", side_effect=["inactive", "active"]),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "gateway_started_at", return_value=started),
            patch.object(ag, "check", return_value=st),
            patch.object(ag, "repair", return_value=(True, "ok")) as m_repair,
            patch.object(ag.time, "time", return_value=now),
        ):
            rc = ag.cmd_watch(types.SimpleNamespace())
        self.assertEqual(rc, 0)
        m_repair.assert_called_once()

    def test_cmd_watch_skips_repair_within_2h_and_notifies_once_per_start(self):
        started = 1_700_000_000.0
        now = started + 10 * 60
        one_hour_ago = ag.datetime.fromtimestamp(now - 3600, ag.c.TZ).isoformat(timespec="seconds")
        st = {"agents": {"sameen": 0}, "down": ["sameen"], "preparing": [], "uptime_s": 600}
        self._write_state({"repairs": [{"at": one_hour_ago, "why": "prev", "ok": True}]})
        with (
            patch.object(ag, "unit_state", side_effect=["inactive", "active", "inactive", "active"]),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "try_lock", side_effect=[_DummyLock(), _DummyLock()]),
            patch.object(ag, "gateway_started_at", return_value=started),
            patch.object(ag, "check", return_value=st),
            patch.object(ag, "repair") as m_repair,
            patch.object(ag, "notify", return_value=True) as m_notify,
            patch.object(ag.time, "time", return_value=now),
        ):
            ag.cmd_watch(types.SimpleNamespace())
            ag.cmd_watch(types.SimpleNamespace())
        m_repair.assert_not_called()
        m_notify.assert_called_once()
        self.assertEqual(self._read_state()["told_start"], int(started))

    def test_cmd_watch_skips_repair_when_three_in_24h(self):
        started = 1_700_000_000.0
        now = started + 10 * 60
        repairs = [
            {"at": ag.datetime.fromtimestamp(now - h * 3600, ag.c.TZ).isoformat(timespec="seconds")}
            for h in (9, 6, 3)
        ]
        self._write_state({"repairs": repairs})
        st = {"agents": {"reese": 0}, "down": ["reese"], "preparing": [], "uptime_s": 600}
        with (
            patch.object(ag, "unit_state", side_effect=["inactive", "active"]),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "gateway_started_at", return_value=started),
            patch.object(ag, "check", return_value=st),
            patch.object(ag, "repair") as m_repair,
            patch.object(ag, "notify", return_value=True) as m_notify,
            patch.object(ag.time, "time", return_value=now),
        ):
            ag.cmd_watch(types.SimpleNamespace())
        m_repair.assert_not_called()
        m_notify.assert_called_once()

    def test_cmd_watch_rechecks_hourly_once_a_start_checked_out(self):
        started = 1_700_000_000.0
        clock = {"now": started + 10 * 60}
        healthy = {"agents": {"root": 46, "sameen": 47}, "down": [], "preparing": [], "uptime_s": 600}
        starts = {"at": started}
        with (
            patch.object(ag, "unit_state", side_effect=lambda unit: "inactive" if unit == ag.MAINT_UNIT else "active"),
            patch.object(ag, "doctor_running", return_value=False),
            patch.object(ag, "try_lock", side_effect=lambda: _DummyLock()),
            patch.object(ag, "gateway_started_at", side_effect=lambda: starts["at"]),
            patch.object(ag, "check", return_value=healthy) as m_check,
            patch.object(ag.time, "time", side_effect=lambda: clock["now"]),
        ):
            ag.cmd_watch(types.SimpleNamespace())          # first look after this start: full check
            clock["now"] = started + 20 * 60
            ag.cmd_watch(types.SimpleNamespace())          # checked out 10 min ago: skipped
            self.assertEqual(m_check.call_count, 1)
            clock["now"] = started + 75 * 60
            ag.cmd_watch(types.SimpleNamespace())          # an hour later: checked again
            self.assertEqual(m_check.call_count, 2)
            starts["at"] = started + 80 * 60               # the gateway restarted
            clock["now"] = started + 90 * 60
            ag.cmd_watch(types.SimpleNamespace())
            self.assertEqual(m_check.call_count, 3)
        self.assertEqual(self._read_state()["ok_start"], int(started + 80 * 60))

    # 4. notify()
    def test_notify_uses_first_non_avoid_account_and_falls_back_on_error(self):
        with (
            patch.object(ag, "unit_state", return_value="active"),
            patch.object(ag.c, "send") as m_send,
        ):
            ok = ag.notify("hello", avoid=("root",))
        self.assertTrue(ok)
        m_send.assert_called_once_with("sameen", "hello")

        with (
            patch.object(ag, "unit_state", return_value="active"),
            patch.object(ag.c, "send", side_effect=[RuntimeError("fail"), None]) as m_send,
        ):
            ok = ag.notify("hello", avoid=("root",))
        self.assertTrue(ok)
        self.assertEqual([call.args[0] for call in m_send.call_args_list], ["sameen", "reese"])

    def test_notify_inactive_uses_direct_send_and_logs_when_all_fail(self):
        with (
            patch.object(ag, "unit_state", return_value="inactive"),
            patch.object(ag.c, "send") as m_send,
            patch.object(ag, "direct_send", return_value=True) as m_direct,
        ):
            ok = ag.notify("down!", avoid=("root",))
        self.assertTrue(ok)
        m_send.assert_not_called()
        m_direct.assert_called_once_with("sameen", "down!")

        with (
            patch.object(ag, "unit_state", return_value="inactive"),
            patch.object(ag.c, "send") as m_send,
            patch.object(ag, "direct_send", return_value=False) as m_direct,
        ):
            ok = ag.notify("still down")
        self.assertFalse(ok)
        m_send.assert_not_called()
        self.assertEqual(m_direct.call_count, 2)
        self.assertIn("could not notify: still down", self.log_file.read_text())

    # 5. changed_keys()
    def test_changed_keys_returns_dotted_names_without_values(self):
        before = self.root / "before.json"
        after = self.root / "after.json"
        before.write_text(json.dumps({
            "nested": {"secret": "OLD_VAL", "same": 1},
            "removed": "GONE_VAL",
        }))
        after.write_text(json.dumps({
            "nested": {"secret": "NEW_VAL", "same": 1},
            "added": "ADDED_VAL",
        }))
        keys = ag.changed_keys(before, after)
        self.assertEqual(keys, ["added", "nested.secret", "removed"])
        joined = "\n".join(keys)
        for val in ("OLD_VAL", "NEW_VAL", "GONE_VAL", "ADDED_VAL"):
            self.assertNotIn(val, joined)

    # 6. repair()
    def test_repair_happy_path_quiet_false(self):
        before_st = {"agents": {"root": 0, "sameen": 2}, "down": ["root"], "preparing": []}
        after_st = {"agents": {"root": 3, "sameen": 2}, "down": [], "preparing": []}
        backup_dirs = []

        def fake_backup(dest):
            backup_dirs.append(dest)

        with (
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "check", return_value=before_st),
            patch.object(ag.shutil, "disk_usage", return_value=types.SimpleNamespace(free=10 * 1024 ** 3)),
            patch.object(ag, "backup_size", return_value=100 * 1024 ** 2),
            patch.object(ag, "notify") as m_notify,
            patch.object(ag, "systemctl") as m_sys,
            patch.object(ag, "unit_state", side_effect=["inactive", "active"]),
            patch.object(ag, "backup", side_effect=fake_backup),
            patch.object(ag, "run_doctor", return_value=0) as m_doc,
            patch.object(ag, "changed_keys", return_value=[]),
            patch.object(ag, "wait_agents", return_value=(after_st, True)),
            patch.object(ag, "sh"),
        ):
            ok, line = ag.repair("root down", quiet=False)

        self.assertTrue(ok)
        self.assertIn("2 个 agent 都可用", line)
        m_sys.assert_any_call("stop", ag.UNIT, timeout=400)
        self.assertEqual(len(backup_dirs), 1)
        self.assertEqual(backup_dirs[0].parent, self.backups_dir)
        self.assertRegex(backup_dirs[0].name, r"^agent-db-\d{8}-\d{6}$")
        m_doc.assert_called_once()
        self.assertEqual(m_notify.call_count, 2)
        repairs = self._read_state()["repairs"]
        self.assertEqual(len(repairs), 1)
        self.assertTrue(repairs[0]["ok"])

    def test_repair_quiet_true_never_notifies(self):
        before_st = {"agents": {"root": 0}, "down": ["root"], "preparing": []}
        after_st = {"agents": {"root": 1}, "down": [], "preparing": []}
        with (
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "check", return_value=before_st),
            patch.object(ag.shutil, "disk_usage", return_value=types.SimpleNamespace(free=10 * 1024 ** 3)),
            patch.object(ag, "backup_size", return_value=100 * 1024 ** 2),
            patch.object(ag, "notify") as m_notify,
            patch.object(ag, "systemctl"),
            patch.object(ag, "unit_state", side_effect=["inactive", "active"]),
            patch.object(ag, "backup"),
            patch.object(ag, "run_doctor", return_value=0),
            patch.object(ag, "changed_keys", return_value=[]),
            patch.object(ag, "wait_agents", return_value=(after_st, True)),
            patch.object(ag, "sh"),
        ):
            ok, _ = ag.repair("maint", quiet=True)
        self.assertTrue(ok)
        m_notify.assert_not_called()

    def test_repair_wait_fails_twice_restarts_and_mentions_down_agents(self):
        before_st = {"agents": {"root": 0}, "down": ["root"], "preparing": []}
        fail_st = {"agents": {"root": 0, "harold": 0}, "down": ["harold", "root"], "preparing": []}
        with (
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "check", return_value=before_st),
            patch.object(ag.shutil, "disk_usage", return_value=types.SimpleNamespace(free=10 * 1024 ** 3)),
            patch.object(ag, "backup_size", return_value=100 * 1024 ** 2),
            patch.object(ag, "notify"),
            patch.object(ag, "systemctl") as m_sys,
            patch.object(ag, "unit_state", side_effect=["inactive", "active"]),
            patch.object(ag, "backup"),
            patch.object(ag, "run_doctor", return_value=1),
            patch.object(ag, "changed_keys", return_value=[]),
            patch.object(ag, "wait_agents", side_effect=[(fail_st, False), (fail_st, False)]),
            patch.object(ag, "sh"),
        ):
            ok, line = ag.repair("stuck", quiet=True)
        self.assertFalse(ok)
        m_sys.assert_any_call("restart", ag.UNIT, timeout=400)
        self.assertIn("harold", line)
        self.assertIn("root", line)

    def test_repair_low_disk_aborts_without_stopping(self):
        before_st = {"agents": {"root": 0}, "down": ["root"], "preparing": []}
        with (
            patch.object(ag, "try_lock", return_value=_DummyLock()),
            patch.object(ag, "check", return_value=before_st),
            patch.object(ag.shutil, "disk_usage", return_value=types.SimpleNamespace(free=100)),
            patch.object(ag, "backup_size", return_value=100 * 1024 ** 2),
            patch.object(ag, "notify"),
            patch.object(ag, "systemctl") as m_sys,
        ):
            ok, _ = ag.repair("disk test", quiet=True)
        self.assertFalse(ok)
        m_sys.assert_not_called()

    def test_repair_lock_held_returns_none_without_stopping(self):
        with (
            patch.object(ag, "try_lock", return_value=None),
            patch.object(ag, "systemctl") as m_sys,
        ):
            ok, _ = ag.repair("locked", quiet=True)
        self.assertIsNone(ok)
        m_sys.assert_not_called()

    # 7. cmd_direct()
    def test_cmd_direct_no_token_returns_2(self):
        args = types.SimpleNamespace(account="root")
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            contextlib.redirect_stderr(stderr),
        ):
            rc = ag.cmd_direct(args)
        self.assertEqual(rc, 2)

    def test_cmd_direct_success_returns_0(self):
        args = types.SimpleNamespace(account="root")

        class _Resp:
            def __enter__(self):
                return io.StringIO('{"ok": true}')

            def __exit__(self, *exc):
                return False

        with (
            patch.dict(os.environ, {"TELEGRAM_ROOT_BOT_TOKEN": "123:SECRET_TOKEN"}),
            patch.object(ag.sys, "stdin", io.StringIO("hi")),
            patch.object(ag.urllib.request, "urlopen", return_value=_Resp()),
        ):
            rc = ag.cmd_direct(args)
        self.assertEqual(rc, 0)

    def test_cmd_direct_error_returns_1_without_leaking_token(self):
        args = types.SimpleNamespace(account="root")
        token = "123456:SUPER_SECRET_TOKEN_XYZ"
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, {"TELEGRAM_ROOT_BOT_TOKEN": token}),
            patch.object(ag.sys, "stdin", io.StringIO("hi")),
            patch.object(
                ag.urllib.request,
                "urlopen",
                side_effect=RuntimeError(f"failed for https://api.telegram.org/bot{token}/sendMessage"),
            ),
            contextlib.redirect_stderr(stderr),
        ):
            rc = ag.cmd_direct(args)
        self.assertEqual(rc, 1)
        self.assertNotIn(token, stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
