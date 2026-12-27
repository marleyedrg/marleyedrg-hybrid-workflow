import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DISPATCH_WAVE = REPO_ROOT / "skill" / "scripts" / "dispatch_wave.py"
QUEUE_PY = REPO_ROOT / "skill" / "scripts" / "queue.py"

FAKE_DISPATCH = """#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
role = "default"
name = ""
done_file = ""
rest = []
i = 0
while i < len(args):
    a = args[i]
    if a == "--role":
        role = args[i + 1]; i += 2; continue
    if a == "--name":
        name = args[i + 1]; i += 2; continue
    if a == "--done-file":
        done_file = args[i + 1]; i += 2; continue
    rest.append(a); i += 1
worktree = rest[0] if rest else ""
prompt = rest[1] if len(rest) > 1 else ""
log_path = os.environ.get("FAKE_DISPATCH_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "role": role, "name": name, "done_file": done_file,
            "worktree": worktree, "worker_index": os.environ.get("HW_WORKER_INDEX"),
        }) + "\\n")
behavior = os.environ.get("FAKE_DISPATCH_BEHAVIOR", "complete:" + name)
mode, _, target = behavior.partition(":")
if mode == "fail":
    if target == "*" or name == target or name.endswith(target):
        sys.stderr.write("fake dispatch: failed for " + name + "\\n")
        sys.exit(3)
    if done_file:
        with open(done_file, "w", encoding="utf-8") as fh:
            fh.write("1700000000.000000\\n")
elif mode == "complete":
    if target == "*" or name == target or name.endswith(target):
        if done_file:
            with open(done_file, "w", encoding="utf-8") as fh:
                fh.write("1700000000.000000\\n")
print("pane-" + name)
""".strip()

FAKE_HERDR = """#!/usr/bin/env python3
import os
import sys

log_path = os.environ.get("FAKE_HERDR_LOG")
args = sys.argv[1:]
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(" ".join(args) + "\\n")
sub = args[1] if len(args) > 1 else ""
if sub == "read":
    pane = args[2] if len(args) > 2 else ""
    name = pane[len("pane-"):] if pane.startswith("pane-") else pane
    text = os.environ.get("FAKE_HERDR_TEXT", "")
    if text:
        sys.stdout.write(text)
    else:
        loop = os.environ.get("FAKE_HERDR_LOOP")
        if loop and name == os.environ.get("FAKE_HERDR_LOOP_TARGET", ""):
            sys.stdout.write("working...\\nError: build failed for mod 123\\nError: build failed for mod 456\\n")
        else:
            sys.stdout.write("still working...\\n")
elif sub in ("send-keys", "close"):
    pass
sys.exit(0)
""".strip()


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
    return result


class DispatchWaveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-b", "main", str(self.repo)], check=True, capture_output=True)
        git(self.repo, "config", "user.name", "Test Bot")
        git(self.repo, "config", "user.email", "test@example.com")
        (self.repo / "README.md").write_text("base\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "init")
        self.baseline = git(self.repo, "rev-parse", "HEAD").stdout.strip()

        self.state = self.root / "scratch" / "hybrid-queue.json"
        self.plan = self.root / "plan.md"
        self.plan.write_text(
            "### Slice t1 — First\n"
            "- **Risk:** low | **Files:** a.py | **Deps:** - | **Contracts:** - | **Role:** backend\n"
            "- **Accept:** pytest -q\n"
            "### Slice t2 — Second\n"
            "- **Risk:** low | **Files:** b.py | **Deps:** - | **Contracts:** - | **Role:** ui\n"
            "- **Accept:** pytest -q\n",
            encoding="utf-8",
        )

        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.fake_dispatch = self.bin_dir / "fake-dispatch.py"
        self.fake_dispatch.write_text(FAKE_DISPATCH, encoding="utf-8")
        self.fake_dispatch.chmod(0o755)
        self.fake_herdr = self.bin_dir / "fake-herdr.py"
        self.fake_herdr.write_text(FAKE_HERDR, encoding="utf-8")
        self.fake_herdr.chmod(0o755)
        self.dispatch_log = self.root / "dispatch.jsonl"
        self.herdr_log = self.root / "herdr.log"
        self.base_dir = self.root / "worktrees"

        result = self.run_queue("init", "--from-plan", str(self.plan), "--force")
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_queue(self, *args):
        return subprocess.run(
            [sys.executable, str(QUEUE_PY), "--state", str(self.state), *args],
            capture_output=True, text=True,
        )

    def run_wave(self, *extra, behavior="complete:*", loop_target=None, text=None):
        env = dict(os.environ)
        env["FAKE_DISPATCH_LOG"] = str(self.dispatch_log)
        env["FAKE_HERDR_LOG"] = str(self.herdr_log)
        env["FAKE_DISPATCH_BEHAVIOR"] = behavior
        if text is not None:
            env["FAKE_HERDR_TEXT"] = text
        if loop_target is not None:
            env["FAKE_HERDR_LOOP"] = "1"
            env["FAKE_HERDR_LOOP_TARGET"] = loop_target
        for key in ("HYBRID_WORKER", "HYBRID_WORKER_CMD", "DELEGATE_ACTIVE"):
            env.pop(key, None)
        self.dispatch_log.unlink(missing_ok=True)
        self.herdr_log.unlink(missing_ok=True)
        return subprocess.run(
            [
                sys.executable, str(DISPATCH_WAVE),
                "--state", str(self.state),
                "--repo", str(self.repo),
                "--plan", str(self.plan),
                "--base-dir", str(self.base_dir),
                "--dispatch-bin", str(self.fake_dispatch),
                "--herdr-bin", str(self.fake_herdr),
                "--watchdog-interval", "0.3",
                "--watchdog-stall", "0.6",
                "--timeout", "15",
                "--json",
                *extra,
            ],
            capture_output=True, text=True, env=env, timeout=60,
        )

    def dispatch_records(self):
        if not self.dispatch_log.exists():
            return []
        return [json.loads(line) for line in self.dispatch_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_dispatches_two_ready_slices_in_parallel_worktrees(self):
        result = self.run_wave("--ids", "t1,t2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["baseline"], self.baseline)
        self.assertEqual([r["id"] for r in payload["results"]], ["t1", "t2"])
        for entry in payload["results"]:
            self.assertEqual(entry["exit_code"], 0, entry)
            self.assertIn("hw/", entry["branch"])
            self.assertTrue(Path(entry["worktree"]).is_dir())
            self.assertTrue(entry["pane_id"].startswith("pane-"))
        t1, t2 = payload["results"]
        self.assertEqual(t1["role"], "backend")
        self.assertEqual(t2["role"], "ui")
        self.assertNotEqual(t1["worktree"], t2["worktree"])
        records = self.dispatch_records()
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["name"], "t1-backend")
        self.assertEqual(records[1]["name"], "t2-ui")
        self.assertEqual(records[0]["worker_index"], "1")
        self.assertEqual(records[1]["worker_index"], "2")
        # temp done files cleaned up
        self.assertEqual(list(self.root.glob("hw-done-*")), [])
        # worktrees still exist (never auto-deleted)
        self.assertTrue(Path(t1["worktree"]).is_dir())
        self.assertTrue(Path(t2["worktree"]).is_dir())

    def test_auto_selects_ready_wave(self):
        result = self.run_wave("--auto", "--max", "2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual([r["id"] for r in payload["results"]], ["t1", "t2"])

    def test_watchdog_aborts_only_stalled_pane_healthy_sibling_finishes(self):
        result = self.run_wave(
            "--ids", "t1,t2",
            behavior="complete:backend",
            loop_target="t2-ui",
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        by_id = {r["id"]: r for r in payload["results"]}
        self.assertEqual(by_id["t1"]["exit_code"], 0)
        self.assertIn("still working...", by_id["t1"]["report"] or "")
        self.assertEqual(by_id["t2"]["exit_code"], 125)
        self.assertIn("repetitive error loop", by_id["t2"]["reason"])
        # only the stalled pane was closed
        herdr = self.herdr_log.read_text(encoding="utf-8").splitlines()
        closes = [line for line in herdr if line.startswith("pane close ")]
        self.assertEqual(closes, ["pane close pane-t2-ui"])
        sends = [line for line in herdr if line.startswith("pane send-keys ")]
        self.assertEqual(sends, ["pane send-keys pane-t2-ui C-c"])

    def test_empty_ready_wave_exits_cleanly(self):
        result = self.run_queue("done", "--id", "t1", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_queue("done", "--id", "t2", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_wave("--auto")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["results"], [])
        self.assertEqual(payload["baseline"], self.baseline)

    def test_bootstrap_failure_isolated_from_healthy_sibling(self):
        # Remove t2 from queue state so queue.py status lookup fails for t2,
        # while t1 remains healthy and is dispatched.
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state["items"] = [item for item in state["items"] if item["id"] != "t2"]
        self.state.write_text(json.dumps(state), encoding="utf-8")
        result = self.run_wave("--ids", "t1,t2")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        by_id = {r["id"]: r for r in payload["results"]}
        self.assertEqual(by_id["t1"]["exit_code"], 0)
        self.assertNotEqual(by_id["t2"]["exit_code"], 0)
        self.assertIn("not found", by_id["t2"]["reason"])

    def test_spawn_failure_isolated_from_healthy_sibling(self):
        # fake dispatch fails non-zero for t2 while t1 completes normally.
        result = self.run_wave("--ids", "t1,t2", behavior="fail:ui")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        by_id = {r["id"]: r for r in payload["results"]}
        self.assertEqual(by_id["t1"]["exit_code"], 0)
        self.assertNotEqual(by_id["t2"]["exit_code"], 0)
        self.assertIn("dispatch failed", by_id["t2"]["reason"])
        self.assertTrue(Path(by_id["t2"]["worktree"]).is_dir())

    def test_worktree_never_deleted_after_failure(self):
        result = self.run_wave("--ids", "t1,t2", behavior="complete:backend", loop_target="t2-ui")
        payload = json.loads(result.stdout)
        by_id = {r["id"]: r for r in payload["results"]}
        self.assertEqual(by_id["t2"]["exit_code"], 125)
        self.assertTrue(Path(by_id["t2"]["worktree"]).is_dir())

    def test_close_flag_closes_completed_panes(self):
        result = self.run_wave("--ids", "t1", "--close")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        herdr = self.herdr_log.read_text(encoding="utf-8").splitlines()
        self.assertIn("pane close pane-t1-backend", herdr)

    def test_watchdog_stall_reports_reason_at_exact_boundary(self):
        sys.path.insert(0, str(DISPATCH_WAVE.parent))
        import dispatch_wave

        reason = dispatch_wave.detect_watchdog_reason(
            "still working...\n",
            last_seen="still working...\n",
            last_change=1000.0,
            now=1002.0,
            stall=2.0,
        )
        self.assertIn("critical stall", reason)
        self.assertEqual(
            dispatch_wave.detect_watchdog_reason(
                "still working...\n",
                last_seen="still working...\n",
                last_change=1000.0,
                now=1001.9,
                stall=2.0,
            ),
            "",
        )

    def test_watchdog_stall_beats_timeout_with_frozen_pane(self):
        result = self.run_wave(
            "--ids", "t1",
            "--timeout", "3",
            "--watchdog-interval", "1",
            "--watchdog-stall", "2",
            behavior="complete:other",
            text="still working...\n",
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        entry = payload["results"][0]
        self.assertEqual(entry["exit_code"], 125, entry)
        self.assertIn("critical stall", entry["reason"])
        herdr = self.herdr_log.read_text(encoding="utf-8").splitlines()
        self.assertIn("pane close pane-t1-backend", herdr)


if __name__ == "__main__":
    unittest.main()
