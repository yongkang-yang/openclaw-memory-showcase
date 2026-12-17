import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack, closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).resolve().parents[1] / "cron-fallback"
LOADER = importlib.machinery.SourceFileLoader("cron_fallback", str(SCRIPT))
fallback = importlib.util.module_from_spec(importlib.util.spec_from_loader(LOADER.name, LOADER))
with patch.dict(sys.modules, {"oc_common": types.ModuleType("oc_common")}):
    LOADER.exec_module(fallback)

ZSTD = shutil.which("zstd")
REAL_RUN = subprocess.run


class ErrorClassificationTests(unittest.TestCase):
    def test_account_patterns(self):
        for error in (
            "Automation HAS NO RECORDED INFERENCE ACCOUNT. Runtime CODEX would run OpenAI",
            "The runtime is incompatible with its recorded inference account.",
            "The account was removed or signed out.",
        ):
            with self.subTest(error=error):
                self.assertIsNotNone(fallback.eligible_reason({"error": error, "provider": "openai"}))
        for error in ("has no recorded inference account", "Runtime codex would run"):
            with self.subTest(error=error):
                self.assertIsNone(fallback.eligible_reason({"error": error}))

    def test_limit_patterns(self):
        for error in (
            "hit your weekly limit", "hit your usage limit", "usage limit", "rate limit",
            "rate_limit", "overloaded", "session limit", "5-hour limit",
        ):
            with self.subTest(error=error):
                entry = {"error": error.upper(), "provider": "anthropic"}
                self.assertEqual(fallback.eligible_reason(entry), error)
                entry["provider"] = "openai"
                self.assertIsNone(fallback.eligible_reason(entry))
                entry["model"] = "claude-haiku-5-5"
                self.assertEqual(fallback.eligible_reason(entry), error)

    def test_unrelated_error(self):
        entry = {"error": "cron trigger evaluation failed (timeout)", "provider": "anthropic"}
        self.assertIsNone(fallback.eligible_reason(entry))


class CronFallbackTests(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        temp = contexts.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(temp)
        self.state = self.root / "separate/state.json"
        self.db = self.root / "agents/sameen/agent/openclaw-agent.sqlite"
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE transcript_events (session_id TEXT, seq INTEGER, "
                         "event_json TEXT, event_zstd BLOB, message_role TEXT)")
        self.at = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        self.entry = {
            "jobId": "job1", "jobName": "market-news", "runId": "run1", "status": "error",
            "error": "Hit your weekly limit", "provider": "anthropic",
            "ts": int(self.at.timestamp() * 1000) - 1000,
            "runAtMs": int(self.at.timestamp() * 1000) - 5000,
            "sessionId": "session1", "sessionKey": "agent:sameen:cron:job1:run:session1",
        }
        self.entries = [self.entry]
        self.jobs = []
        self.enable_calls = []
        self.enable_returncode = 0
        self.job = {
            "name": "market-news", "enabled": False, "agentId": "sameen",
            "sessionTarget": "isolated", "payload": {"kind": "agentTurn", "timeoutSeconds": 900},
            "delivery": {"mode": "announce", "channel": "telegram", "accountId": "news-bot"},
        }
        self.prompt = "[cron:job1 market-news] 已筛选的候选\r\n\n保留结尾空格 "
        self.payloads = [{"text": "  市场新闻  ", "mediaUrl": None}]
        self.status = "ok"
        self.returncode = 0
        self.replays = []
        self.send = Mock()
        contexts.enter_context(patch.object(fallback.oc_common, "send", self.send, create=True))
        contexts.enter_context(patch.object(fallback, "OPENCLAW", self.root))
        contexts.enter_context(patch.object(fallback, "now", lambda: self.at))
        contexts.enter_context(patch.dict(os.environ, {
            "CRON_FALLBACK_STATE": str(self.state), "OPENCLAW_LOG_DIR": str(self.root),
        }))
        self.subprocess_run = contexts.enter_context(patch.object(subprocess, "run", side_effect=self.run_cli))

    def run_cli(self, argv, **kwargs):
        if argv == ["zstd", "-d", "-c"]:
            return REAL_RUN(argv, **kwargs)
        self.assertEqual(argv[0], "openclaw")
        if argv[1:3] == ["automations", "runs"]:
            self.assertEqual(argv[3:], ["--all", "--limit", "200", "--json"])
            data = {"entries": self.entries}
        elif argv[1:3] == ["automations", "list"]:
            self.assertEqual(argv[3:], ["--all", "--json"])
            data = {"jobs": self.jobs}
        elif argv[1:3] == ["automations", "enable"]:
            self.assertEqual(len(argv), 4)
            self.enable_calls.append(argv[3])
            return subprocess.CompletedProcess(argv, self.enable_returncode, "", "enable failed")
        elif argv[1:3] == ["automations", "get"]:
            self.assertIn(argv[3], {entry.get("jobId") for entry in self.entries})
            self.assertEqual(len(argv), 4)
            data = self.job
        elif argv[1] == "agent":
            prompt_path = Path(argv[argv.index("--message-file") + 1])
            self.replays.append((argv, kwargs, prompt_path.read_bytes().decode(),
                                 fallback.load_state(self.state)))
            data = {"status": self.status, "result": {"payloads": self.payloads}}
            return subprocess.CompletedProcess(argv, self.returncode,
                                               "OpenClaw diagnostic\n" + json.dumps(data),
                                               "error from OpenClaw" if self.returncode else "")
        else:
            self.fail(f"Unexpected command {argv}")
        return subprocess.CompletedProcess(argv, 0, json.dumps(data), "")

    def add_event(self, content, seq=1, role="user", session="session1", compressed=False):
        event = json.dumps({"type": "message", "message": {"role": role, "content": content}})
        blob = None
        if compressed:
            blob = REAL_RUN([ZSTD, "-c"], input=event.encode(), capture_output=True,
                            check=True).stdout
            event = None
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT INTO transcript_events VALUES (?, ?, ?, ?, ?)",
                         (session, seq, event, blob, role))

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = fallback.main(args)
        self.assertEqual(code, expected, err.getvalue())
        if expected == 0:
            self.assertEqual(err.getvalue(), "")
        return out.getvalue(), err.getvalue()

    def seed(self, runs):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({"runs": runs, "notices": {}}), encoding="utf-8")

    def record(self, job, at, result="replayed"):
        return {"job": job, "jobId": job, "at": at.isoformat(), "result": result, "detail": ""}

    def test_first_user_event_json(self):
        self.add_event("other session", seq=0, session="other")
        self.add_event("assistant reply", seq=0, role="assistant")
        self.add_event("later user event", seq=2)
        self.add_event(self.prompt)
        self.assertEqual(fallback.read_prompt("sameen", "session1"), self.prompt)

    @unittest.skipUnless(ZSTD, "zstd is unavailable")
    def test_zstd_prompt(self):
        self.add_event(self.prompt, compressed=True)
        self.assertEqual(fallback.read_prompt("sameen", "session1"), self.prompt)
        self.assertEqual(self.subprocess_run.call_args.args[0], ["zstd", "-d", "-c"])

    def test_list_content(self):
        self.add_event([{"type": "text", "text": self.prompt}, {"type": "image"},
                        {"type": "text", "text": "second block"}])
        self.assertEqual(fallback.read_prompt("sameen", "session1"), self.prompt + "\nsecond block")

    def test_replay_reserves_state_delivers_and_dedupes(self):
        self.add_event(self.prompt)
        self.job["agentId"] = "root"  # The original session's agent takes precedence.
        self.payloads += [{"text": "报道", "mediaUrl": "https://example.invalid/chart.png"}]
        out, _ = self.invoke("scan")
        self.assertIn("market-news", out)
        argv, kwargs, sent_prompt, state_at_start = self.replays[0]
        self.assertEqual(state_at_start["runs"]["run1"]["result"], "running")
        self.assertEqual(sent_prompt, fallback.PREFACE.format(name="market-news") + self.prompt)
        self.assertEqual(argv, [
            "openclaw", "agent", "--agent", "sameen", "--session-key",
            f"agent:sameen:cron-fallback:job1:{self.entry['runAtMs']}", "--model",
            fallback.MODEL, "--message-file", argv[9], "--timeout", "900", "--json",
        ])
        self.assertEqual(kwargs["timeout"], 1020)
        self.assertFalse(Path(argv[9]).exists())
        self.send.assert_called_once_with("news-bot", "市场新闻  \n\n报道",
                                          media=["https://example.invalid/chart.png"])
        self.assertEqual(self.invoke("scan"), ("", ""))
        self.assertEqual(len(self.replays), 1)
        output = json.loads(self.invoke("status")[0])
        self.assertEqual(output["counts"], {"replayed": 1})
        self.assertEqual(output["recent"][0]["runId"], "run1")

    def test_running_record_is_deduped_after_interruption(self):
        self.add_event(self.prompt)
        self.seed({"run1": self.record("job1", self.at, "running")})
        self.assertEqual(self.invoke("scan"), ("", ""))
        self.assertEqual(self.replays, [])
        self.send.assert_not_called()

    def test_budget_limits(self):
        old = self.at - timedelta(hours=2)
        hourly = {str(i): self.record(str(i), self.at, "failed") for i in range(6)}
        self.assertIsNotNone(fallback.budget_reason(hourly, "job1", self.at))
        boundary = self.at - timedelta(hours=1)
        hourly["0"] = self.record("0", boundary)
        self.assertIsNone(fallback.budget_reason(hourly, "job1", self.at))

        # Use the middle of the machine's local day for the calendar-day limit.
        noon = self.at.astimezone().replace(hour=12)
        daily = {str(i): self.record(str(i), noon - timedelta(hours=2)) for i in range(30)}
        self.assertIsNotNone(fallback.budget_reason(daily, "job1", noon))
        daily["0"] = self.record("0", noon - timedelta(days=1))
        self.assertIsNone(fallback.budget_reason(daily, "job1", noon))

        per_job = {"a": self.record("job1", old, "silent"),
                   "b": self.record("job1", old, "running")}
        self.assertIsNotNone(fallback.budget_reason(per_job, "job1", self.at))
        self.assertIsNone(fallback.budget_reason(per_job, "job2", self.at))
        per_job["b"] = self.record("job1", self.at - timedelta(hours=6))
        per_job["c"] = self.record("job1", self.at, "skipped-budget")
        per_job["d"] = self.record("job1", self.at, "failed-no-prompt")
        self.assertIsNone(fallback.budget_reason(per_job, "job1", self.at))

    def test_only_one_budget_notice_per_day(self):
        self.add_event(self.prompt)
        old = self.at - timedelta(hours=2)
        self.seed({"a": self.record("job1", old), "b": self.record("job1", old)})
        self.invoke("scan")
        self.send.assert_called_once_with("root", fallback.BUDGET_NOTICE + "market-news")
        self.entry["runId"] = "run2"
        self.invoke("scan")
        self.send.assert_called_once()
        self.assertEqual(self.replays, [])
        state = fallback.load_state(self.state)
        self.assertEqual(state["runs"]["run1"]["result"], "skipped-budget")
        self.assertEqual(state["runs"]["run2"]["result"], "skipped-budget")
        self.assertEqual(len(state["notices"]), 1)

        self.at += timedelta(days=1)
        self.entry["ts"] += 86400000
        self.entry["runId"] = "run3"
        state["runs"].update(c=self.record("job1", self.at), d=self.record("job1", self.at))
        fallback.save_state(self.state, state)
        self.invoke("scan")
        self.assertEqual(self.send.call_count, 2)

    def test_no_reply_silent(self):
        self.add_event(self.prompt)
        self.payloads = [{"text": " \nNO_REPLY  ", "mediaUrl": "https://example.invalid/photo"}]
        self.invoke("scan")
        self.send.assert_not_called()
        self.assertEqual(fallback.load_state(self.state)["runs"]["run1"]["result"], "silent")

    def test_delivery_none_no_send(self):
        self.add_event(self.prompt)
        self.job["delivery"] = {"mode": "none"}
        self.job["payload"].pop("timeoutSeconds")
        self.entry.pop("sessionKey")
        self.invoke("scan")
        self.assertEqual(self.replays[0][1]["timeout"], 720)
        self.send.assert_not_called()
        self.assertEqual(fallback.load_state(self.state)["runs"]["run1"]["result"], "replayed")

    def test_failed_without_retry(self):
        self.add_event(self.prompt)
        for index, (status, returncode) in enumerate([("error", 0), ("ok", 9)], 1):
            with self.subTest(status=status, returncode=returncode):
                self.entry = dict(self.entry, runId=f"failure{index}")
                self.entries = [self.entry]
                self.status, self.returncode = status, returncode
                _, err = self.invoke("scan", expected=1)
                self.assertIn(self.entry["runId"], err)
                self.assertEqual(self.invoke("scan"), ("", ""))
                state = fallback.load_state(self.state)
                self.assertEqual(state["runs"][self.entry["runId"]]["result"], "failed")
                self.assertEqual(len(self.replays), index)
        self.send.assert_not_called()

    def test_no_prompt_and_prunes_old_entries(self):
        self.seed({"old": self.record("job1", self.at - timedelta(days=8))})
        self.invoke("scan")
        runs = fallback.load_state(self.state)["runs"]
        self.assertEqual(set(runs), {"run1"})
        self.assertEqual(runs["run1"]["result"], "failed-no-prompt")
        self.assertEqual(self.replays, [])

    def test_no_transcript_uses_job_message_without_trigger(self):
        self.job["payload"]["message"] = "按手册 3.4 节执行"
        self.invoke("scan")
        self.assertEqual(len(self.replays), 1)
        self.assertIn("[cron:job1 market-news] 按手册 3.4 节执行", self.replays[0][2])
        self.assertEqual(fallback.load_state(self.state)["runs"]["run1"]["result"], "replayed")

    def test_no_transcript_with_trigger_is_not_rebuilt(self):
        self.job["payload"]["message"] = "下面是脚本预筛出的候选："
        self.job["trigger"] = {"script": "return {fire: true}"}
        self.invoke("scan")
        self.assertEqual(self.replays, [])
        self.assertEqual(fallback.load_state(self.state)["runs"]["run1"]["result"], "failed-no-prompt")

    def test_ineligible_runs_are_unmarked(self):
        self.add_event(self.prompt)
        for entry, job in (
            (dict(self.entry, status="ok"), self.job),
            (dict(self.entry, ts=self.entry["ts"] - 3 * 3600000), self.job),
            (dict(self.entry, error="unrelated"), self.job),
            (self.entry, dict(self.job, sessionTarget="main")),
            (self.entry, dict(self.job, payload={"kind": "systemEvent"})),
        ):
            with self.subTest(entry=entry, job=job):
                self.entries, self.job = [entry], job
                self.assertEqual(self.invoke("scan"), ("", ""))
        self.assertFalse(self.state.exists())
        self.assertEqual(self.replays, [])

    def test_dry_run_changes_nothing(self):
        self.add_event(self.prompt)
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        output, _ = self.invoke("scan", "--dry-run")
        self.assertIn("market-news", output)
        self.assertIn("run1", output)
        self.assertIn("hit your weekly limit", output)
        self.assertIn(str(len(self.prompt)), output)
        after = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        self.assertEqual(before, after)
        self.assertFalse(self.state.parent.exists())
        self.assertEqual(self.replays, [])
        self.send.assert_not_called()

        self.seed({"old": self.record("job1", self.at - timedelta(days=8))})
        original_state = self.state.read_bytes()
        self.invoke("scan", "--dry-run")
        self.assertEqual(self.state.read_bytes(), original_state)

    def test_lock_busy_is_quiet(self):
        self.state.parent.mkdir()
        with self.state.with_suffix(".json.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.invoke("scan"), ("", ""))
            self.assertEqual(self.invoke("scan", "--dry-run"), ("", ""))
        self.subprocess_run.assert_not_called()

    def configure_reenable(self):
        self.disabled_at = self.at - timedelta(minutes=10)
        self.disabled = {"reason": "consecutive-failures", "consecutiveErrors": 10,
                         "atMs": int(self.disabled_at.timestamp() * 1000)}
        self.heartbeat = {
            "id": "heartbeat", "name": "heartbeat-root", "enabled": False,
            "sessionTarget": "main", "schedule": {"kind": "every"},
            "payload": {"kind": "agentTurn"},
            "state": {"lastError": "Session event execution failed", "autoDisabled": self.disabled},
        }
        self.jobs = [self.heartbeat]
        self.recovered = {"status": "ok", "provider": "anthropic",
                          "ts": self.disabled["atMs"] + 120_000}
        self.entries = [self.recovered]

    def log_limit(self, at, message="cli terminal failure: provider=claude-cli WEEKLY LIMIT"):
        path = self.root / f"openclaw-{fallback.local_day(at)}.log"
        with path.open("a", encoding="utf-8") as log:
            log.write('unparseable\n{"1": "cli terminal failure: provider=claude-cli weekly limit"}\n')
            timestamp = at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            log.write(json.dumps({"1": message, "_meta": {"date": timestamp}}) + "\n")

    def test_reenable_from_gateway_log_and_dedupe(self):
        # The outage evidence falls on the local day before the auto-disable.
        self.at = self.at.astimezone().replace(hour=0, minute=11)
        self.configure_reenable()
        self.log_limit(self.disabled_at - timedelta(seconds=180))
        self.seed({})  # Legacy state contains only replay records and notices.
        out, _ = self.invoke("scan")
        self.assertIn("已重新启用 heartbeat-root", out)
        self.send.assert_called_once_with(
            "root", "♻️ **已自动恢复** · `heartbeat-root`\n\n"
            "> **原因**：Claude 额度用尽期间连续失败 10 次，被 OpenClaw 自动停用。\n"
            "> **现在**：Claude 已恢复，任务已重新启用。\n\n_cron-fallback 自动处理_",
        )
        self.assertEqual(json.loads(self.invoke("status")[0])["reenabled"], {
            "heartbeat": {"job": "heartbeat-root", "at": self.at.isoformat(),
                          "autoDisabledAtMs": self.disabled["atMs"]},
        })
        self.assertEqual(self.invoke("scan"), ("", ""))
        self.assertEqual(self.enable_calls, ["heartbeat"])
        self.send.assert_called_once()

    def test_reenable_requires_claude_evidence_and_recovery(self):
        for case in ("no evidence", "no success", "same time", "openai", "equal limit", "newer limit"):
            with self.subTest(case=case):
                self.configure_reenable()
                if case != "no evidence":
                    self.heartbeat["state"]["lastError"] = "usage limit"
                if case == "no success":
                    self.entries = []
                if case == "same time":
                    self.recovered["ts"] = self.disabled["atMs"]
                if case == "openai":
                    self.recovered["provider"] = "openai"
                if case in ("newer limit", "equal limit"):
                    ts = self.recovered["ts"] + (1000 if case == "newer limit" else 0)
                    self.log_limit(datetime.fromtimestamp(ts / 1000, timezone.utc))
                self.assertEqual(self.invoke("scan"), ("", ""))
                self.assertFalse(self.state.exists())
        self.assertEqual(self.enable_calls, [])
        self.send.assert_not_called()

    def test_reenable_only_recurring_agent_turns_auto_disabled_for_failures(self):
        for overrides in (
            {"schedule": {"kind": "at"}}, {"state": {"lastError": "usage limit"}},
            {"payload": {"kind": "systemEvent"}}, {"enabled": True},
            {"state": {"lastError": "usage limit", "autoDisabled": {"reason": "operator"}}},
        ):
            with self.subTest(overrides=overrides):
                self.configure_reenable()
                self.heartbeat["state"]["lastError"] = "usage limit"
                self.heartbeat.update(overrides)
                self.assertEqual(self.invoke("scan"), ("", ""))
        self.assertEqual(self.enable_calls, [])
        self.assertFalse(self.state.exists())
        self.send.assert_not_called()

    def test_reenable_from_last_error_and_claude_model_without_logs(self):
        self.configure_reenable()
        self.heartbeat["schedule"]["kind"] = "cron"
        self.heartbeat["state"]["lastError"] = "Hit your usage limit"
        self.recovered.update(provider=None, model="claude-haiku-5-5")
        self.invoke("scan")
        self.assertEqual(self.enable_calls, ["heartbeat"])
        self.send.assert_called_once()

    def test_reenable_rolling_cap_and_pruning(self):
        self.configure_reenable()
        self.heartbeat["state"]["lastError"] = "usage limit"
        for _ in range(3):
            self.invoke("scan")
            self.at += timedelta(days=1)
            self.disabled["atMs"] += 86_400_000
            self.recovered["ts"] += 86_400_000
        self.assertEqual(self.invoke("scan"), ("", ""))
        self.assertEqual(self.enable_calls, ["heartbeat"] * 3)
        self.at += timedelta(days=4, seconds=1)
        self.invoke("scan")
        self.assertEqual(self.enable_calls, ["heartbeat"] * 4)
        self.assertEqual(self.send.call_count, 4)

    def test_reenable_dedupes_after_pruning_the_record(self):
        self.configure_reenable()
        self.heartbeat["state"]["lastError"] = "usage limit"
        self.invoke("scan")
        self.at += timedelta(days=8)
        self.assertEqual(self.invoke("scan"), ("", ""))
        self.assertEqual(self.enable_calls, ["heartbeat"])
        self.assertEqual(fallback.load_state(self.state)["reenabled"], {})
        self.send.assert_called_once()

    def test_reenable_dry_run_changes_nothing(self):
        self.configure_reenable()
        self.heartbeat["state"]["lastError"] = "usage limit"
        self.seed({"old": self.record("job1", self.at - timedelta(days=8))})
        before = self.state.read_bytes()
        out, _ = self.invoke("scan", "--dry-run")
        self.assertIn("将重新启用 heartbeat-root", out)
        self.assertEqual(self.state.read_bytes(), before)
        self.assertFalse(self.state.with_suffix(".json.lock").exists())
        self.assertEqual(self.enable_calls, [])
        self.send.assert_not_called()

    def test_enable_failure_keeps_replay_results(self):
        self.configure_reenable()
        self.heartbeat["state"]["lastError"] = "usage limit"
        self.entries.append(self.entry)
        self.add_event(self.prompt)
        self.enable_returncode = 1
        _, err = self.invoke("scan", expected=1)
        self.assertIn("enable failed", err)
        state = fallback.load_state(self.state)
        self.assertEqual(state["runs"]["run1"]["result"], "replayed")
        self.assertEqual(state["reenabled"], {})
        self.assertEqual(self.enable_calls, ["heartbeat"])
        self.send.assert_called_once_with("news-bot", "市场新闻")
        commands = [call.args[0][1:3] for call in self.subprocess_run.call_args_list]
        self.assertEqual(commands.count(["automations", "runs"]), 1)
        self.assertLess(commands.index(["automations", "get"]), commands.index(["automations", "enable"]))


if __name__ == "__main__":
    unittest.main()
