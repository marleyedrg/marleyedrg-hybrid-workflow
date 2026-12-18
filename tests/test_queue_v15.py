import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
QUEUE_PY = REPO_ROOT / "skill" / "scripts" / "queue.py"


class QueueV15Tests(unittest.TestCase):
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

    def init_single(self, deps=""):
        result = self.run_queue("init")
        self.assertEqual(result.returncode, 0, result.stderr)

    def add_item(self, item_id, *, deps="", risk="low"):
        args = [
            "add",
            "--id",
            item_id,
            "--title",
            f"Item {item_id}",
            "--files",
            f"src/{item_id}.py",
            "--acceptance",
            "pytest -q",
            "--risk",
            risk,
        ]
        if deps:
            args += ["--deps", deps]
        result = self.run_queue(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        if risk == "high":
            result = self.run_queue("approve", "--id", item_id)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_start_with_baseline_records_sha(self):
        self.init_single()
        self.add_item("t1")
        result = self.run_queue(
            "start", "--id", "t1", "--mode", "serial",
            "--baseline", self.head, "--repo", str(self.repo),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.load_state()["items"][0]
        self.assertEqual(item["status"], "executando")
        self.assertEqual(item["baseline"], self.head)

    def test_start_with_baseline_dirty_tree_fails_code_2(self):
        self.init_single()
        self.add_item("t1")
        (self.repo / "untracked.txt").write_text("x\n", encoding="utf-8")
        result = self.run_queue(
            "start", "--id", "t1", "--mode", "serial",
            "--baseline", self.head, "--repo", str(self.repo),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("árvore suja", result.stderr)
        self.assertEqual(self.load_state()["items"][0]["status"], "na_fila")

    def test_start_with_invalid_baseline_fails_code_2(self):
        self.init_single()
        self.add_item("t1")
        result = self.run_queue(
            "start", "--id", "t1", "--mode", "serial",
            "--baseline", "deadbeef", "--repo", str(self.repo),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("baseline inválido", result.stderr)

    def test_fail_prints_rollback_instruction_without_executing(self):
        self.init_single()
        self.add_item("t1")
        self.assertEqual(
            self.run_queue(
                "start", "--id", "t1", "--mode", "serial",
                "--baseline", self.head, "--repo", str(self.repo),
            ).returncode,
            0,
        )
        dirty = self.repo / "a.txt"
        dirty.write_text("changed\n", encoding="utf-8")
        result = self.run_queue("fail", "--id", "t1", "--reason", "erro")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"rollback (Executor): git reset --hard {self.head}", result.stdout
        )
        self.assertIn("(somente na branch de trabalho)", result.stdout)
        self.assertEqual(dirty.read_text(encoding="utf-8"), "changed\n")

    def test_done_with_baseline_requires_record(self):
        self.init_single()
        self.add_item("t1")
        self.assertEqual(
            self.run_queue(
                "start", "--id", "t1", "--mode", "serial",
                "--baseline", self.head, "--repo", str(self.repo),
            ).returncode,
            0,
        )
        self.assertEqual(self.run_queue("validating", "--id", "t1").returncode, 0)
        result = self.run_queue("done", "--id", "t1")
        self.assertEqual(result.returncode, 2)
        self.assertIn("record", result.stderr)

        result = self.run_queue("record", "--id", "t1", "--none")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_queue("done", "--id", "t1", "--commit", self.head)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        item = state["items"][0]
        self.assertEqual(item["status"], "concluido")
        self.assertEqual(item["commit"], self.head)
        self.assertTrue(item["recorded"])
        self.assertEqual(state["slices_since_compact"], 1)

    def test_record_stores_contracts_and_deviations(self):
        self.init_single()
        self.add_item("t1")
        self.assertEqual(self.run_queue("start", "--id", "t1").returncode, 0)
        result = self.run_queue(
            "record", "--id", "t1",
            "--contract", "c1", "--contract", "c2",
            "--deviation", "d1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.load_state()["items"][0]
        self.assertEqual(item["actual_contracts"], ["c1", "c2"])
        self.assertEqual(item["deviations"], ["d1"])
        self.assertTrue(item["recorded"])

    def test_record_rejects_wrong_status(self):
        self.init_single()
        self.add_item("t1")
        result = self.run_queue("record", "--id", "t1", "--none")
        self.assertNotEqual(result.returncode, 0)

    def test_legacy_done_without_baseline_needs_no_record(self):
        self.init_single()
        self.add_item("t1")
        self.assertEqual(self.run_queue("start", "--id", "t1").returncode, 0)
        self.assertEqual(self.run_queue("validating", "--id", "t1").returncode, 0)
        self.assertEqual(self.run_queue("done", "--id", "t1").returncode, 0)

    def test_status_short_and_compacted(self):
        self.init_single()
        self.add_item("t1")
        self.run_queue(
            "start", "--id", "t1", "--mode", "serial",
            "--baseline", self.head, "--repo", str(self.repo),
        )
        self.run_queue("record", "--id", "t1", "--contract", "c1")
        result = self.run_queue("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.strip().splitlines()
        self.assertLessEqual(len(lines), 30)
        self.assertIn(self.head[:8], result.stdout)
        self.assertIn("next_action", result.stdout)
        self.assertIn("slices_since_compact", result.stdout)
        # in_progress never listed as pending start
        next_action_line = [l for l in lines if l.startswith("next_action:")][0]
        self.assertNotIn("start 't1'", next_action_line)

        self.run_queue("validating", "--id", "t1")
        self.run_queue("record", "--id", "t1", "--none")
        self.run_queue("done", "--id", "t1")
        self.assertEqual(self.load_state()["slices_since_compact"], 1)
        result = self.run_queue("compacted")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.load_state()["slices_since_compact"], 0)

    def test_prompt_includes_dep_actual_contracts_and_scope_rules(self):
        self.init_single()
        self.add_item("t1")
        self.add_item("t2", deps="t1")
        self.assertEqual(self.run_queue("start", "--id", "t1").returncode, 0)
        self.run_queue(
            "record", "--id", "t1",
            "--contract", "api retorna 200", "--deviation", "sem paginação",
        )
        self.assertEqual(self.run_queue("validating", "--id", "t1").returncode, 0)
        self.assertEqual(self.run_queue("done", "--id", "t1").returncode, 0)

        result = self.run_queue("prompt", "--id", "t2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Contratos reais de t1: api retorna 200", result.stdout)
        self.assertIn("Regras de escopo:", result.stdout)
        self.assertIn("Não altere testes fora", result.stdout)
        self.assertIn("RELATÓRIO", result.stdout)

    def test_help_lists_record_and_compacted(self):
        result = subprocess.run(
            [sys.executable, str(QUEUE_PY), "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("record", result.stdout)
        self.assertIn("compacted", result.stdout)


if __name__ == "__main__":
    unittest.main()
