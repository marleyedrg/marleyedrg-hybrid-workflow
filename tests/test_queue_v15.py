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

    def test_help_lists_show_record_status_compacted_start(self):
        result = subprocess.run(
            [sys.executable, str(QUEUE_PY), "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("show", "record", "status", "compacted", "start"):
            self.assertIn(name, result.stdout)

    def test_start_retry_dirty_tree_rollback_and_third_attempt_blocks(self):
        self.init_single()
        self.add_item("t1")
        result = self.run_queue(
            "start", "--id", "t1", "--mode", "serial",
            "--baseline", self.head, "--repo", str(self.repo),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        self.assertEqual(state["items"][0]["attempts"], 1)

        dirty = self.repo / "a.txt"
        dirty.write_text("dirty\n", encoding="utf-8")
        result = self.run_queue("start", "--id", "t1", "--retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"rollback (Executor): git reset --hard {self.head}", result.stdout
        )
        self.assertIn("(somente na branch de trabalho)", result.stdout)
        self.assertEqual(dirty.read_text(encoding="utf-8"), "dirty\n")
        item = self.load_state()["items"][0]
        self.assertEqual(item["status"], "executando")
        self.assertEqual(item["attempts"], 2)

        result = self.run_queue("start", "--id", "t1", "--retry")
        self.assertEqual(result.returncode, 2)
        self.assertIn(
            "máx. 2 tentativas: replaneje a fatia (revisão tNr2) ou devolva ao usuário",
            result.stderr,
        )
        self.assertEqual(self.load_state()["items"][0]["attempts"], 2)

    def test_start_retry_allowed_from_validating_or_falhou(self):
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
        result = self.run_queue("start", "--id", "t1", "--retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"rollback (Executor): git reset --hard {self.head}", result.stdout
        )

        state = self.load_state()
        state["items"][0]["status"] = "falhou"
        state["items"][0]["attempts"] = 1
        self.state.write_text(json.dumps(state), encoding="utf-8")
        result = self.run_queue("start", "--id", "t1", "--retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.load_state()["items"][0]["status"], "executando")
        self.assertEqual(self.load_state()["items"][0]["attempts"], 2)

    def test_start_retry_allowed_after_fail_with_baseline(self):
        self.init_single()
        self.add_item("t1")
        self.assertEqual(
            self.run_queue(
                "start", "--id", "t1", "--mode", "serial",
                "--baseline", self.head, "--repo", str(self.repo),
            ).returncode,
            0,
        )
        result = self.run_queue("fail", "--id", "t1", "--reason", "assert falhou")
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.load_state()["items"][0]
        self.assertEqual(item["status"], "na_fila")
        self.assertEqual(item["attempts"], 1)
        result = self.run_queue("start", "--id", "t1", "--retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.load_state()["items"][0]
        self.assertEqual(item["status"], "executando")
        self.assertEqual(item["attempts"], 2)
        self.assertIn(
            f"rollback (Executor): git reset --hard {self.head}", result.stdout
        )

    def test_init_from_plan_preserves_casos_and_legacy_state_without_casos(self):
        plan = Path(self.tmp.name) / "plan.md"
        plan.write_text(
            "### Slice t1 — Com casos\n"
            "- **Risk:** low | **Files:** a.py | **Deps:** - | **Contracts:** -\n"
            "- **Casos:** caso um; caso dois\n"
            "- **Accept:** pytest -q\n",
            encoding="utf-8",
        )
        result = self.run_queue("init", "--from-plan", str(plan))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.load_state()["items"][0]["casos"], ["caso um", "caso dois"]
        )

        legacy = {
            "version": 1,
            "max_parallel_worktrees": 3,
            "slices_since_compact": 0,
            "created_at": "2025-01-01T00:00:00+00:00",
            "items": [
                {
                    "id": "t1",
                    "title": "Legado",
                    "files": ["a.py"],
                    "contracts": [],
                    "deps": [],
                    "acceptance": ["pytest -q"],
                    "risk": "low",
                    "status": "na_fila",
                    "mode": None,
                    "attempts": 0,
                    "worktree": None,
                    "notes": "",
                    "updated_at": "2025-01-01T00:00:00+00:00",
                }
            ],
        }
        self.state.write_text(json.dumps(legacy), encoding="utf-8")
        result = self.run_queue("show", "--id", "t1", "--prompt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Casos:\n", result.stdout)
        result = self.run_queue("status")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_show_prompt_includes_casos_dep_contracts_and_rules(self):
        plan = Path(self.tmp.name) / "plan.md"
        plan.write_text(
            "### Slice t1 — Base\n"
            "- **Risk:** low | **Files:** a.py | **Deps:** - | **Contracts:** -\n"
            "- **Accept:** pytest -q\n"
            "### Slice t2 — Dependente\n"
            "- **Risk:** low | **Files:** b.py | **Deps:** `t1` | **Contracts:** api\n"
            "- **Casos:** caso um; caso dois\n"
            "- **Accept:** pytest -q\n",
            encoding="utf-8",
        )
        result = self.run_queue("init", "--from-plan", str(plan))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_queue("start", "--id", "t1").returncode, 0)
        self.run_queue("record", "--id", "t1", "--contract", "api retorna 200")
        self.assertEqual(self.run_queue("validating", "--id", "t1").returncode, 0)
        self.assertEqual(self.run_queue("done", "--id", "t1").returncode, 0)

        result = self.run_queue("show", "--id", "t2", "--prompt")
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("Casos:", out)
        self.assertIn("- caso um", out)
        self.assertIn("- caso dois", out)
        self.assertIn("Contratos reais de t1: api retorna 200", out)
        self.assertIn("pode ler outros arquivos", out)
        self.assertIn("só pode editar", out)
        self.assertIn("Escreva testes para cada item de Casos:", out)
        self.assertIn("só adicionar linhas", out)
        self.assertIn("skip/xfail", out)
        self.assertIn("Accept", out)
        self.assertIn("RELATÓRIO", out)
        for field in ("STATUS", "FILES", "DEVIATIONS", "TESTS", "TESTS_ADDED", "NOTES"):
            self.assertIn(field, out)

    def test_show_prompt_has_identical_static_rules_prefix_before_id(self):
        self.init_single()
        self.add_item("t1")
        self.add_item("t2")
        out1 = self.run_queue("show", "--id", "t1", "--prompt")
        out2 = self.run_queue("show", "--id", "t2", "--prompt")
        self.assertEqual(out1.returncode, 0, out1.stderr)
        self.assertEqual(out2.returncode, 0, out2.stderr)
        self.assertEqual(out1.stdout.split("ID:", 1)[0], out2.stdout.split("ID:", 1)[0])
        self.assertIn("Regras de escopo:", out1.stdout.split("ID:", 1)[0])

    def test_init_from_plan_without_markdown_bold_and_objetivo_in_prompt(self):
        plan = Path(self.tmp.name) / "plan.md"
        plan.write_text(
            "### Slice t1 — Sem negrito\n"
            "- Files: a.py\n"
            "- Risk: low\n"
            "- Objetivo: fazer X\n"
            "- Accept: pytest -q\n",
            encoding="utf-8",
        )
        result = self.run_queue("init", "--from-plan", str(plan))
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.load_state()["items"][0]
        self.assertEqual(item["id"], "t1")
        self.assertEqual(item["risk"], "low")
        self.assertEqual(item["files"], ["a.py"])
        self.assertEqual(item["objetivo"], "fazer X")
        result = self.run_queue("show", "--id", "t1", "--prompt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Objetivo: fazer X", result.stdout)

    def test_start_retry_prints_git_clean_fd(self):
        self.init_single()
        self.add_item("t1")
        result = self.run_queue(
            "start", "--id", "t1", "--mode", "serial",
            "--baseline", self.head, "--repo", str(self.repo),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_queue("start", "--id", "t1", "--retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"rollback (Executor): git reset --hard {self.head} && git clean -fd",
            result.stdout,
        )


if __name__ == "__main__":
    unittest.main()
