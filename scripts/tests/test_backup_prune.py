"""Offline retention and safety tests for scripts/backup-prune."""
import contextlib
from datetime import datetime
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "backup-prune"
LOADER = importlib.machinery.SourceFileLoader("backup_prune", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
prune = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(prune)
NOW_TEXT = "2026-11-13T12:00:00+00:00"
NOW = datetime.fromisoformat(NOW_TEXT).timestamp()


class BackupPruneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.times = {}

    def make(self, rel, age=40, directory=False, content=b"backup"):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if directory:
            path.mkdir()
        else:
            path.write_bytes(content)
        self.times[path] = NOW - age * 86400
        return path

    def run_prune(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.object(prune, "item_time", side_effect=lambda path: self.times[path]),
              contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr)):
            code = prune.main(["--home", str(self.home), "--now", NOW_TEXT, *args])
        self.assertEqual(code, 0)
        return stdout.getvalue(), stderr.getvalue()

    def report(self, *args):
        output, errors = self.run_prune("--json", *args)
        self.assertEqual(errors, "")
        return json.loads(output)

    def test_agent_db_keeps_three_newest_across_both_locations(self):
        paths = []
        for index, age in enumerate((1, 2, 5, 20, 40)):
            base = ".openclaw/repair-backups/agent-db" if index % 2 else "agent-tmp/backup/agents"
            paths.append(self.make(f"{base}-{index}", age, directory=True))
        result = self.report()
        self.assertEqual(result["kept"], 3)
        self.assertEqual(len(result["deleted"]), 2)
        self.assertEqual([p.exists() for p in paths], [True, True, True, False, False])

    def test_agent_db_alone_is_kept_even_when_old(self):
        path = self.make(".openclaw/repair-backups/agent-db-only", 60, directory=True)
        self.assertEqual(self.report()["kept"], 1)
        self.assertTrue(path.exists())

    def test_agent_db_age_and_count_are_independent_limits(self):
        for index, age in enumerate((1, 20, 21, 22)):
            self.make(f".openclaw/repair-backups/agent-db-{index}", age, directory=True)
        self.assertEqual(len(self.report()["deleted"]), 3)

    def test_agent_db_deletes_fourth_even_when_young(self):
        for index in range(4):
            self.make(f"agent-tmp/backup/agents-{index}", index + 1, directory=True)
        self.assertEqual(len(self.report()["deleted"]), 1)

    def test_deploy_backups_and_exclusions(self):
        old = self.make(".openclaw/scripts/a.bak-before-x-20261001", 31)
        young = self.make(".openclaw/scripts/b.bak-before-x-20261001", 29)
        manual = self.make(".openclaw/agents/root/agent/openclaw-agent.sqlite.bak-20261001", 31)
        untouched = [self.make(rel) for rel in (
            ".openclaw/node_modules/a.bak-before-x-20261001",
            ".openclaw/scripts/.git/a.bak-before-x-20261001",
            ".openclaw/openclaw.json.bak", ".openclaw/openclaw.json.bak.1",
            ".openclaw/openclaw.json.bak-before-x",
            ".openclaw/extensions/e/a.bak-before-x",
            ".openclaw/agents/root/agent/a.bak-before-x",
            ".openclaw/state/a.bak-before-x",
            ".local/share/newsdb/backups/a.bak-before-x",
            ".openclaw/persona-backups/a.bak-before-x",
            "persona-backups/a.bak-before-x",
        )]
        result = self.report("--only", "deploy-bak")
        self.assertEqual(result["kept"], 1)
        self.assertEqual(len(result["deleted"]), 2)
        self.assertFalse(old.exists())
        self.assertFalse(manual.exists())
        self.assertTrue(young.exists())
        self.assertTrue(all(path.exists() for path in untouched))

    def test_migration_patterns_old_and_young(self):
        for base, suffix in ((".openclaw/agents/root/agent", "pre-startup-migration"),
                             (".openclaw/state", "pre-startup-migration"),
                             (".openclaw/state", "doctor-cron")):
            for label, age in (("old", 31), ("young", 29)):
                self.make(f"{base}/a.{suffix}-{label}.bak", age)
        result = self.report("--only", "migration-bak")
        self.assertEqual(result["kept"], 3)
        self.assertEqual(len(result["deleted"]), 3)
        for path in self.times:
            self.assertEqual(path.exists(), "young" in path.name)

    def test_repair_and_stage_patterns(self):
        for base, separator in ((".openclaw/repair-backups", "/"),
                                (".openclaw/changes", "/"), ("agent-tmp/backup", "/"),
                                (".openclaw/shared/backup-before", "-"),
                                ("agent-tmp/backup", "-"), ("agent-tmp/stage", "/")):
            for label, age in (("old", 31), ("young", 29)):
                self.make(f"{base}{separator}{label}", age, directory=True)
        # Direct entries in agent-tmp/backup are a separate pattern from its siblings.
        old_file = self.make("agent-tmp/backup/file-old", 31)
        young_file = self.make("agent-tmp/backup/file-young", 29)
        agent = self.make(".openclaw/repair-backups/agent-db-alone", 60, directory=True)
        self.report("--only", "repair-dirs", "stage")
        for path in self.times:
            if path == agent:
                self.assertTrue(path.exists())
            else:
                self.assertEqual(path.exists(), "young" in path.name)
        self.assertFalse(old_file.exists())
        self.assertTrue(young_file.exists())

    def test_cron_account_sweep_is_live_and_only_direct_files_are_pruned(self):
        base = ".openclaw/repair-backups/cron-account-sweep"
        old = self.make(f"{base}/old.bak", 31)
        young = self.make(f"{base}/young.bak", 29)
        nested = self.make(f"{base}/nested/old.bak", 60)
        result = self.report("--only", "repair-dirs")
        self.assertFalse(old.exists())
        self.assertTrue(young.exists())
        self.assertTrue(nested.exists())
        self.assertTrue((self.home / base).is_dir())
        self.assertEqual(result["kept"], 1)

    def test_item_time_uses_newest_recursive_ctime_and_ignores_mtime(self):
        root = self.make("tree", directory=True)
        child = self.make("tree/nested/file")
        link = self.home / "tree/link"
        link.symlink_to(child)
        os.utime(root, (0, 0))
        os.utime(child, (0, 0))
        entries = [root, root / "nested", child, link]
        self.assertEqual(prune.item_time(root), max(p.lstat().st_ctime for p in entries))
        self.assertEqual(prune.item_time(child), child.lstat().st_ctime)

    def test_item_time_date_wins_and_invalid_date_is_ignored(self):
        dated = self.make("x-20991231")
        self.assertEqual(prune.item_time(dated), datetime(2099, 12, 31).timestamp())
        invalid = self.make("x-20990230")
        self.assertEqual(prune.item_time(invalid), invalid.lstat().st_ctime)

    def test_symlink_candidate_is_refused_and_target_survives(self):
        target = self.make("target")
        link = self.home / ".openclaw/a.bak-before-link"
        link.parent.mkdir()
        link.symlink_to(target)
        output, errors = self.run_prune("--json")
        self.assertIn("refused .openclaw/a.bak-before-link:", errors)
        self.assertEqual(json.loads(output)["kept"], 1)
        self.assertTrue(link.is_symlink())
        self.assertEqual(target.read_bytes(), b"backup")

    def test_unsafe_whole_directories_are_kept(self):
        for name in ("symlink", "protected"):
            self.make(f"agent-tmp/stage/{name}", directory=True)
        target = self.make("target")
        (self.home / "agent-tmp/stage/symlink/link").symlink_to(target)
        protected = self.make("agent-tmp/stage/protected/.git/config")
        output, errors = self.run_prune("--only", "stage", "--json")
        self.assertEqual(json.loads(output)["kept"], 2)
        self.assertEqual(errors.count("refused "), 2)
        self.assertTrue(protected.exists())
        self.assertTrue(target.exists())

    def test_safety_live_files_outside_home_and_whole_database_backup(self):
        for name in ("openclaw.json", "a.sqlite", "a.sqlite-wal", "a.sqlite-shm", "a.db"):
            path = self.make(f".openclaw/changes/{name}")
            with self.assertRaisesRegex(ValueError, "live database or config"):
                prune.safety_check(path, self.home, "repair-dirs")
        with self.assertRaisesRegex(ValueError, "outside home"):
            prune.safety_check(self.home.parent, self.home, "repair-dirs")
        backup = self.make("agent-tmp/stage/snapshot", directory=True)
        self.make("agent-tmp/stage/snapshot/live.sqlite")
        result = self.report("--only", "stage")
        self.assertEqual(result["deleted"][0]["bytes"], 6)
        self.assertFalse(backup.exists())

    def test_dry_run_and_exact_summary(self):
        path = self.make("agent-tmp/stage/old", 40, directory=True)
        self.make("agent-tmp/stage/old/data", content=b"x" * 1048576)
        output, errors = self.run_prune("--dry-run")
        self.assertEqual(errors, "")
        self.assertEqual(output.splitlines(), [
            "would delete agent-tmp/stage/old 1M 40.0d (stage)",
            "backup-prune (dry run): would delete 1 items, free 1.0 MB, kept 0",
        ])
        self.assertTrue(path.exists())
        output, _ = self.run_prune()
        self.assertEqual(output.splitlines()[-1],
                         "backup-prune: deleted 1 items, freed 1.0 MB, kept 0")

    def test_json_only_stage_and_repeatable_only(self):
        stage = self.make("agent-tmp/stage/old", 31.25, directory=True)
        deploy = self.make(".openclaw/a.bak-before-x")
        migration = self.make(".openclaw/state/a.doctor-cron-x.bak")
        result = self.report("--only", "stage")
        self.assertEqual(result, {"dry_run": False, "deleted": [{
            "path": "agent-tmp/stage/old", "kind": "stage", "bytes": 0, "age_days": 31.2,
        }], "freed_bytes": 0, "kept": 0})
        self.assertFalse(stage.exists())
        self.assertTrue(deploy.exists())
        self.assertTrue(migration.exists())
        result = self.report("--only", "deploy-bak", "--only", "migration-bak")
        self.assertEqual(len(result["deleted"]), 2)

    def test_failure_is_reported_and_counted_as_kept(self):
        path = self.make(".openclaw/a.bak-before-x")
        with patch.object(prune.os, "unlink", side_effect=PermissionError("denied")):
            output, errors = self.run_prune("--json")
        self.assertEqual(errors, "failed .openclaw/a.bak-before-x: denied\n")
        self.assertEqual(json.loads(output)["kept"], 1)
        self.assertTrue(path.exists())

    def test_whole_backup_with_matching_file_is_counted_once(self):
        root = self.make(".openclaw/changes/old", directory=True)
        self.make(".openclaw/changes/old/a.bak-before-x")
        result = self.report()
        self.assertEqual(len(result["deleted"]), 1)
        self.assertFalse(root.exists())

    def test_cli_empty_home(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--home", str(self.home),
                                 "--now", NOW_TEXT, "--json"],
                                capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), {
            "dry_run": False, "deleted": [], "freed_bytes": 0, "kept": 0,
        })
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
