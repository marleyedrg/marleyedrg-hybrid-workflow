import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
QUEUE_PY = REPO_ROOT / "skill" / "scripts" / "queue.py"


class QueueFromPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "scratch" / "hybrid-queue.json"

    def run_queue(self, *args):
        return subprocess.run(
            [sys.executable, str(QUEUE_PY), "--state", str(self.state), *args],
            capture_output=True,
            text=True,
        )

    def init_from_plan(self, content, *extra):
        plan = Path(self.tmp.name) / "plan.md"
        plan.write_text(content, encoding="utf-8")
        return self.run_queue("init", "--from-plan", str(plan), *extra)

    def load_state(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def test_init_from_plan_three_slices(self):
        result = self.init_from_plan(
            """# Plano

## Proposed Changes

### Slice t1 — Primeira fatia
- **Risk:** `low` | **Files:** `src/a.py, tests/test_a.py` | **Deps:** `-` | **Contracts:** `-`
- **Accept:** `pytest tests/test_a.py -q`

### Slice t2 — Segunda fatia
- **Risk:** `medium` | **Files:** `src/b.py` | **Deps:** `t1` | **Contracts:** `api-core`
- **Accept:** `pytest tests/test_b.py -q`
- **Accept:** `ruff check src/b.py`

### Slice t3 — Terceira fatia
- **Risk:** `high` | **Files:** `src/c.py` | **Deps:** `-` | **Contracts:** `-`
- **Accept:** `python3 -m unittest discover -s tests -q`

## Verification Plan
- **Risk:** high
- **Files:** nope.py
- **Accept:** never
"""
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        self.assertEqual(state["max_parallel_worktrees"], 3)
        self.assertEqual([item["id"] for item in state["items"]], ["t1", "t2", "t3"])

        t1, t2, t3 = state["items"]
        self.assertEqual(t1["title"], "Primeira fatia")
        self.assertEqual(t1["files"], ["src/a.py", "tests/test_a.py"])
        self.assertEqual(t1["risk"], "low")
        self.assertEqual(t1["status"], "na_fila")
        self.assertEqual(t1["deps"], [])
        self.assertEqual(t1["contracts"], [])
        self.assertEqual(t1["acceptance"], ["pytest tests/test_a.py -q"])

        self.assertEqual(t2["files"], ["src/b.py"])
        self.assertEqual(t2["risk"], "medium")
        self.assertEqual(t2["status"], "na_fila")
        self.assertEqual(t2["deps"], ["t1"])
        self.assertEqual(t2["contracts"], ["api-core"])
        self.assertEqual(
            t2["acceptance"],
            ["pytest tests/test_b.py -q", "ruff check src/b.py"],
        )

        self.assertEqual(t3["risk"], "high")
        self.assertEqual(t3["status"], "aguardando_aprovacao")
        self.assertEqual(len(state["items"]), 3)

    def test_separate_bullets_without_backticks(self):
        result = self.init_from_plan(
            """### Slice t1 — Bullets separados
- **Risk:** low
- **Files:** src/a.py, tests/test_a.py
- **Deps:** -
- **Contracts:** -
- **Accept:** python3 -m unittest discover -s tests -q
"""
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.load_state()["items"][0]
        self.assertEqual(item["title"], "Bullets separados")
        self.assertEqual(item["risk"], "low")
        self.assertEqual(item["files"], ["src/a.py", "tests/test_a.py"])
        self.assertEqual(item["deps"], [])
        self.assertEqual(item["contracts"], [])
        self.assertEqual(item["acceptance"], ["python3 -m unittest discover -s tests -q"])
        self.assertEqual(item["status"], "na_fila")

    def test_inline_without_backticks(self):
        result = self.init_from_plan(
            "### Slice t1 — Inline\n"
            "- **Risk:** medium | **Files:** a.py, b.py | **Deps:** - | **Contracts:** -\n"
            "- **Accept:** pytest -q\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.load_state()["items"][0]
        self.assertEqual(item["risk"], "medium")
        self.assertEqual(item["files"], ["a.py", "b.py"])
        self.assertEqual(item["acceptance"], ["pytest -q"])

    def test_missing_accept_fails(self):
        result = self.init_from_plan(
            "### Slice t1 — Sem accept\n"
            "- **Risk:** low | **Files:** a.py | **Deps:** - | **Contracts:** -\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Accept", result.stderr)
        self.assertFalse(self.state.exists())

    def test_missing_files_fails(self):
        result = self.init_from_plan(
            "### Slice t1 — Sem files\n"
            "- **Risk:** low | **Files:** - | **Deps:** - | **Contracts:** -\n"
            "- **Accept:** pytest -q\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Files", result.stderr)
        self.assertFalse(self.state.exists())

    def test_more_than_three_files_fails_without_flag(self):
        wide = (
            "### Slice t1 — Larga\n"
            "- **Risk:** low | **Files:** a.py, b.py, c.py, d.py | **Deps:** - | **Contracts:** -\n"
            "- **Accept:** pytest -q\n"
        )
        result = self.init_from_plan(wide)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--allow-wide-slice", result.stderr)
        self.assertFalse(self.state.exists())

        result = self.init_from_plan(wide, "--allow-wide-slice")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.load_state()["items"][0]["files"]), 4)

        self.state.unlink()
        result = self.init_from_plan(wide, "--max-files-per-slice", "4")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.load_state()["items"][0]["files"]), 4)

    def test_duplicate_ids_fail(self):
        result = self.init_from_plan(
            "### Slice t1 — A\n- **Risk:** low | **Files:** a.py\n- **Accept:** pytest -q\n"
            "### Slice t1 — B\n- **Risk:** low | **Files:** b.py\n- **Accept:** pytest -q\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicada", result.stderr)
        self.assertFalse(self.state.exists())

    def test_invalid_risk_fails(self):
        result = self.init_from_plan(
            "### Slice t1 — A\n- **Risk:** extreme | **Files:** a.py\n- **Accept:** pytest -q\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("risk inválido", result.stderr)
        self.assertFalse(self.state.exists())

    def test_existing_subcommands_roundtrip(self):
        result = self.run_queue("init", "--max-worktrees", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        self.assertEqual(state["items"], [])
        self.assertEqual(state["max_parallel_worktrees"], 2)

        result = self.run_queue(
            "add",
            "--id",
            "t1",
            "--title",
            "Item legado",
            "--files",
            "src/a.py",
            "--acceptance",
            "pytest -q",
            "--risk",
            "low",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_queue(
            "add",
            "--id",
            "t2",
            "--title",
            "Item alto risco",
            "--files",
            "src/b.py",
            "--acceptance",
            "pytest -q",
            "--risk",
            "high",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        by_id = {it["id"]: it for it in state["items"]}
        self.assertEqual(by_id["t1"]["status"], "na_fila")
        self.assertEqual(by_id["t2"]["status"], "aguardando_aprovacao")

        self.assertEqual(self.run_queue("approve", "--id", "t2").returncode, 0)
        self.assertEqual(
            self.run_queue("start", "--id", "t1", "--mode", "serial").returncode, 0
        )
        self.assertEqual(self.run_queue("validating", "--id", "t1").returncode, 0)
        self.assertEqual(self.run_queue("done", "--id", "t1").returncode, 0)
        self.assertEqual(
            self.run_queue("start", "--id", "t2", "--mode", "serial").returncode, 0
        )
        self.assertEqual(
            self.run_queue("fail", "--id", "t2", "--reason", "erro").returncode, 0
        )
        self.assertEqual(self.run_queue("prompt", "--id", "t2").returncode, 0)

        result = self.run_queue("status", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads(result.stdout)
        by_id = {it["id"]: it for it in state["items"]}
        self.assertEqual(by_id["t1"]["status"], "concluido")
        self.assertEqual(by_id["t2"]["status"], "na_fila")
        self.assertEqual(by_id["t2"]["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
