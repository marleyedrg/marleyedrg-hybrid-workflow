import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
QUEUE_PY = REPO_ROOT / "skill" / "scripts" / "queue.py"


class QueueParallelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "scratch" / "hybrid-queue.json"
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self._git("init", "-q")
        self._git("config", "user.email", "test@example.com")
        self._git("config", "user.name", "Test")
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        self._git("add", "a.txt")
        self._git("commit", "-q", "-m", "init")
        self.head = self._git("rev-parse", "HEAD").stdout.strip()

    def _git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            capture_output=True,
            text=True,
            check=True,
        )

    def run_queue(self, *args):
        return subprocess.run(
            [sys.executable, str(QUEUE_PY), "--state", str(self.state), *args],
            capture_output=True,
            text=True,
        )

    def load_state(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def init_plan(self, content, *extra):
        plan = Path(self.tmp.name) / "plan.md"
        plan.write_text(content, encoding="utf-8")
        return self.run_queue("init", "--from-plan", str(plan), *extra)

    def add_item(self, item_id, *, files=None, deps="", risk="low", role="default"):
        args = [
            "add",
            "--id",
            item_id,
            "--title",
            f"Item {item_id}",
            "--files",
            files or f"src/{item_id}.py",
            "--acceptance",
            "pytest -q",
            "--risk",
            risk,
            "--role",
            role,
        ]
        if deps:
            args += ["--deps", deps]
        result = self.run_queue(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        if risk == "high":
            result = self.run_queue("approve", "--id", item_id)
            self.assertEqual(result.returncode, 0, result.stderr)

    # -- parsing Role / Parent from plan markdown -------------------------

    def test_parse_role_and_parent_from_plan(self):
        result = self.init_plan(
            "### Slice t1 — Base\n"
            "- **Risk:** low | **Files:** a.py | **Deps:** - | **Contracts:** - | **Role:** backend | **Parent:** root\n"
            "- **Accept:** pytest -q\n"
            "### Slice t2 — No role\n"
            "- **Risk:** low | **Files:** b.py | **Deps:** - | **Contracts:** -\n"
            "- **Accept:** pytest -q\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        items = self.load_state()["items"]
        t1, t2 = items
        self.assertEqual(t1["role"], "backend")
        self.assertEqual(t1["parent"], "root")
        self.assertEqual(t1["branch"], None)
        self.assertEqual(t1["pane_id"], None)
        self.assertEqual(t2["role"], "default")
        self.assertEqual(t2["parent"], None)

    def test_invalid_role_in_plan_fails(self):
        result = self.init_plan(
            "### Slice t1 — Bad role\n"
            "- **Risk:** low | **Files:** a.py | **Deps:** - | **Contracts:** - | **Role:** bogus\n"
            "- **Accept:** pytest -q\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid role", result.stderr)
        self.assertFalse(self.state.exists())

    # -- atomic save_state with fcntl.flock ------------------------------

    def test_save_state_uses_lock_and_atomic_replace(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.assertTrue(self.state.exists())
        self.assertTrue(Path(str(self.state) + ".lock").exists())
        # No leftover temp files after atomic replace
        leftovers = list(self.state.parent.glob(".tmp-hybrid-queue-*"))
        self.assertEqual(leftovers, [])

    # -- start overlap checks against running and validating -------------

    def test_start_rejects_overlap_with_validating(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/x.py")
        self.add_item("t2", files="src/x.py")
        result = self.run_queue("start", "--id", "t1", "--mode", "serial")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_queue("validating", "--id", "t1").returncode, 0)
        # Mark t1 done as a dep so t2 passes the dependency gate and reaches the
        # overlap check against the still-validating t1 via a direct state edit.
        state = self.load_state()
        by_id = {it["id"]: it for it in state["items"]}
        by_id["t2"]["deps"] = []
        by_id["t1"]["status"] = "validating"
        self.state.write_text(json.dumps(state), encoding="utf-8")
        result = self.run_queue("start", "--id", "t2", "--mode", "serial")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Conflict with validating item 't1'", result.stderr)

    def test_start_accepts_role_branch_pane_id(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/x.py")
        result = self.run_queue(
            "start", "--id", "t1", "--mode", "parallel",
            "--worktree", str(self.repo),
            "--branch", "hw/t1",
            "--pane-id", "pane-7",
            "--role", "backend",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.load_state()["items"][0]
        self.assertEqual(item["role"], "backend")
        self.assertEqual(item["branch"], "hw/t1")
        self.assertEqual(item["pane_id"], "pane-7")
        self.assertEqual(item["status"], "running")

    def test_start_rejects_invalid_role(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/x.py")
        result = self.run_queue("start", "--id", "t1", "--role", "bogus")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid role", result.stderr)

    def test_start_worktree_clean_check_uses_worktree_repo(self):
        # Main repo is dirty, but the worktree appears in --worktree; mode parallel
        # must validate the tree at --worktree instead of --repo.
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/x.py")
        (self.repo / "dirty.txt").write_text("x\n", encoding="utf-8")
        result = self.run_queue(
            "start", "--id", "t1", "--mode", "parallel",
            "--worktree", str(self.repo),
            "--baseline", self.head,
            "--repo", str(self.repo),
        )
        # worktree == repo here, so it is still dirty -> fails clean check at repo
        self.assertEqual(result.returncode, 2)
        self.assertIn("dirty working tree", result.stderr)

    def test_start_worktree_clean_check_different_clean_worktree_passes(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/x.py")
        clean_wt = Path(self.tmp.name) / "clean-wt"
        clean_wt.mkdir()
        subprocess.run(["git", "-C", str(clean_wt), "init", "-q"], check=True)
        subprocess.run(
            ["git", "-C", str(clean_wt), "config", "user.email", "t@e.com"], check=True
        )
        subprocess.run(
            ["git", "-C", str(clean_wt), "config", "user.name", "T"], check=True
        )
        (clean_wt / "a.txt").write_text("a\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(clean_wt), "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(clean_wt), "commit", "-q", "-m", "init"], check=True)
        # dirty the main repo
        (self.repo / "dirty.txt").write_text("x\n", encoding="utf-8")
        result = self.run_queue(
            "start", "--id", "t1", "--mode", "parallel",
            "--worktree", str(clean_wt),
            "--baseline", self.head,
            "--repo", str(self.repo),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.load_state()["items"][0]
        self.assertEqual(item["status"], "running")
        self.assertEqual(item["baseline"], self.head)

    # -- ready wave -------------------------------------------------------

    def test_ready_json_returns_conflict_free_wave(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/x.py")
        self.add_item("t2", files="src/y.py")
        self.add_item("t3", files="src/x.py")  # overlaps t1
        result = self.run_queue("ready", "--max", "5", "--allow-same-dir", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        wave_ids = [it["id"] for it in payload["wave"]]
        self.assertEqual(wave_ids, ["t1", "t2"])
        skipped_ids = [s["id"] for s in payload["skipped"]]
        self.assertIn("t3", skipped_ids)
        reason = [s["reason"] for s in payload["skipped"] if s["id"] == "t3"][0]
        self.assertIn("t1", reason)

    def test_ready_respects_max_and_deps_and_awaiting(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        # Add a high-risk item and leave it in awaiting_approval (do not approve).
        result = self.run_queue(
            "add", "--id", "t4", "--title", "High", "--files", "src/w.py",
            "--acceptance", "pytest -q", "--risk", "high",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.add_item("t1", files="src/x.py")
        self.add_item("t2", files="src/y.py", deps="t1")
        result = self.run_queue("ready", "--max", "1", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual([it["id"] for it in payload["wave"]], ["t1"])
        skipped = {s["id"]: s["reason"] for s in payload["skipped"]}
        self.assertIn("t4", skipped)
        self.assertIn("awaiting_approval", skipped["t4"])
        self.assertIn("t2", skipped)
        self.assertIn("dependencies", skipped["t2"])

    def test_ready_excludes_conflicts_with_active_items(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/x.py")
        self.add_item("t2", files="src/x.py")
        self.assertEqual(
            self.run_queue("start", "--id", "t1", "--mode", "serial").returncode, 0
        )
        result = self.run_queue("ready", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["wave"], [])
        self.assertIn("t2", [s["id"] for s in payload["skipped"]])

    def test_ready_empty_queue(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        result = self.run_queue("ready", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload, {"wave": [], "skipped": []})

    def test_ready_blocks_same_directory_by_default_and_allows_with_flag(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/pkg/a.py")
        self.add_item("t2", files="src/pkg/b.py")
        result = self.run_queue("ready", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual([it["id"] for it in payload["wave"]], ["t1"])
        skipped = {s["id"]: s["reason"] for s in payload["skipped"]}
        self.assertIn("t2", skipped)
        self.assertIn("same directory: src/pkg", skipped["t2"])

        result = self.run_queue("ready", "--allow-same-dir", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual([it["id"] for it in payload["wave"]], ["t1", "t2"])
        self.assertEqual(payload["skipped"], [])

    # -- concurrency: simultaneous start must elect exactly one winner ----

    def test_parallel_start_exactly_one_wins(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t0", files="src/t0.py")
        n = 8
        procs = [
            subprocess.Popen(
                [sys.executable, str(QUEUE_PY), "--state", str(self.state),
                 "start", "--id", "t0", "--mode", "parallel"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(n)
        ]
        codes = []
        for proc in procs:
            proc.communicate()
            codes.append(proc.returncode)
        self.assertEqual(codes.count(0), 1, codes)
        item = self.load_state()["items"][0]
        self.assertEqual(item["status"], "running")

    # -- show --prompt role and worktree info ----------------------------

    def test_show_prompt_includes_role_and_worktree_when_set(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/x.py", role="backend")
        result = self.run_queue(
            "start", "--id", "t1", "--mode", "parallel",
            "--worktree", "/wt/t1", "--branch", "hw/t1", "--role", "backend",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_queue("show", "--id", "t1", "--prompt")
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("Role: backend", out)
        self.assertIn("Worktree: /wt/t1 (branch: hw/t1)", out)

    def test_show_prompt_omits_role_default_and_worktree_when_unset(self):
        self.assertEqual(self.run_queue("init").returncode, 0)
        self.add_item("t1", files="src/x.py")
        result = self.run_queue("show", "--id", "t1", "--prompt")
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertNotIn("Role:", out)
        self.assertNotIn("Worktree:", out)


if __name__ == "__main__":
    unittest.main()
