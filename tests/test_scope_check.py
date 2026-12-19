import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCOPE_CHECK_PY = REPO_ROOT / "skill" / "scripts" / "scope_check.py"


class ScopeCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self._git("init", "-q")
        self._git("config", "user.email", "test@example.com")
        self._git("config", "user.name", "Test")

        (self.repo / "src").mkdir()
        (self.repo / "src" / "calc.py").write_text(
            "def add(a, b):\n    return a + b\n", encoding="utf-8"
        )
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_existing.py").write_text(
            "import unittest\n\n\n"
            "class ExistingTests(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(1 + 1, 2)\n",
            encoding="utf-8",
        )
        (self.repo / "poetry.lock").write_text("lock-v1\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-q", "-m", "init")
        self.baseline = self._git("rev-parse", "HEAD").stdout.strip()

    def _git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            capture_output=True,
            text=True,
            check=True,
        )

    def _git_ok(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            capture_output=True,
            text=True,
        )

    def run_scope(self, *args):
        return subprocess.run(
            [sys.executable, str(SCOPE_CHECK_PY), *args],
            capture_output=True,
            text=True,
        )

    def base_args(self, files="src/calc.py", extra=None):
        args = [
            "--repo",
            str(self.repo),
            "--baseline",
            self.baseline,
            "--files",
            files,
        ]
        if extra:
            args.extend(extra)
        return args

    def test_scope_approved_and_out_of_scope_rejected_with_ignore(self):
        calc = self.repo / "src" / "calc.py"
        calc.write_text("def add(a, b):\n    return a + b + 0\n", encoding="utf-8")
        result = self.run_scope(*self.base_args())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        rogue = self.repo / "rogue.py"
        rogue.write_text("x = 1\n", encoding="utf-8")
        result = self.run_scope(*self.base_args())
        self.assertEqual(result.returncode, 2)
        self.assertIn("fora_do_escopo", result.stdout)
        self.assertIn("rogue.py", result.stdout)
        rogue.unlink()

        lockfile = self.repo / "poetry.lock"
        lockfile.write_text("lock-v2\n", encoding="utf-8")
        result = self.run_scope(*self.base_args())
        self.assertEqual(result.returncode, 2)
        self.assertIn("poetry.lock", result.stdout)

        result = self.run_scope(
            *self.base_args(extra=["--ignore", "poetry.lock"])
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_json_output_reports_failures(self):
        rogue = self.repo / "rogue.py"
        rogue.write_text("x = 1\n", encoding="utf-8")
        result = self.run_scope(*self.base_args(extra=["--json"]))
        self.assertEqual(result.returncode, 2)
        data = json.loads(result.stdout)
        self.assertFalse(data["ok"])
        self.assertTrue(
            any(f["check"] == "fora_do_escopo" for f in data["failures"])
        )
        rogue.unlink()
        result = self.run_scope(*self.base_args(extra=["--json"]))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])

    def test_existing_test_addition_and_new_test_file_allowed(self):
        existing = self.repo / "tests" / "test_existing.py"
        existing.write_text(
            existing.read_text(encoding="utf-8")
            + "\n    def test_new(self):\n        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        new_test = self.repo / "tests" / "test_new.py"
        new_test.write_text(
            "import unittest\n\n\nclass NewTests(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        result = self.run_scope(
            *self.base_args(
                files="src/calc.py,tests/test_existing.py,tests/test_new.py"
            )
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_weakened_existing_test_rejected(self):
        existing = self.repo / "tests" / "test_existing.py"
        original = existing.read_text(encoding="utf-8")
        existing.write_text(
            original.replace("self.assertEqual(1 + 1, 2)", "self.assertTrue(True)"),
            encoding="utf-8",
        )
        result = self.run_scope(
            *self.base_args(files="src/calc.py,tests/test_existing.py")
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("teste_enfraquecido", result.stdout)

        existing.write_text(
            "import unittest\n\n\nclass ExistingTests(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(1 + 1, 2)\n",
            encoding="utf-8",
        )
        result = self.run_scope(
            *self.base_args(files="src/calc.py,tests/test_existing.py")
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        existing.write_text(original + "\n# added")
        result = self.run_scope(
            *self.base_args(files="src/calc.py,tests/test_existing.py")
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_removed_test_line_rejected(self):
        existing = self.repo / "tests" / "test_existing.py"
        lines = existing.read_text(encoding="utf-8").splitlines(keepends=True)
        existing.write_text("".join(lines[:-1]), encoding="utf-8")
        result = self.run_scope(
            *self.base_args(files="src/calc.py,tests/test_existing.py")
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("teste_enfraquecido", result.stdout)

    def test_import_only_removal_in_existing_test_is_not_weakened(self):
        existing = self.repo / "tests" / "test_imports.py"
        original = (
            "import unittest\n"
            "from src import calc\n\n\n"
            "class ImportTests(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertEqual(calc.add(1, 1), 2)\n"
        )
        existing.write_text(original, encoding="utf-8")
        self._git("add", "tests/test_imports.py")
        self._git("commit", "-q", "-m", "add existing import test")
        baseline = self._git("rev-parse", "HEAD").stdout.strip()

        variants = (
            ("from src import calc", "from src import calc, add"),
            ("import unittest", "import unittest, sys"),
        )
        for old, new in variants:
            with self.subTest(change=new):
                existing.write_text(original.replace(old, new), encoding="utf-8")
                result = self.run_scope(
                    "--repo",
                    str(self.repo),
                    "--baseline",
                    baseline,
                    "--files",
                    "src/calc.py,tests/test_imports.py",
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("teste_enfraquecido", result.stdout)

    def test_non_import_change_in_existing_test_is_still_weakened(self):
        existing = self.repo / "tests" / "test_mixed.py"
        original = (
            "import unittest\n"
            "from src import calc\n\n\n"
            "class MixedTests(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertEqual(calc.add(1, 1), 2)\n"
        )
        existing.write_text(original, encoding="utf-8")
        self._git("add", "tests/test_mixed.py")
        self._git("commit", "-q", "-m", "add existing mixed test")
        baseline = self._git("rev-parse", "HEAD").stdout.strip()

        variants = {
            "alter_assertion": original.replace(
                "self.assertEqual(calc.add(1, 1), 2)", "self.assertTrue(True)"
            ),
            "remove_assertion": original.replace(
                "        self.assertEqual(calc.add(1, 1), 2)\n", ""
            ),
            "import_and_non_import": original.replace(
                "from src import calc", "from src import calc, add"
            ).replace(
                "        self.assertEqual(calc.add(1, 1), 2)\n", "        pass\n"
            ),
        }
        for name, content in variants.items():
            with self.subTest(change=name):
                self.assertNotEqual(content, original)
                existing.write_text(content, encoding="utf-8")
                result = self.run_scope(
                    "--repo",
                    str(self.repo),
                    "--baseline",
                    baseline,
                    "--files",
                    "src/calc.py,tests/test_mixed.py",
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("teste_enfraquecido", result.stdout)

    def test_skip_markers_rejected(self):
        markers = (
            "@unittest.skip('x')\n",
            "@pytest.mark.skip(reason='x')\n",
            "it.only('x', lambda: None)\n",
            "this.xdescribe('x', lambda: None)\n",
            "t.Skip('x')\n",
        )
        new_test = self.repo / "tests" / "test_skip.py"
        self.addCleanup(lambda: new_test.unlink(missing_ok=True))
        for marker in markers:
            with self.subTest(marker=marker.strip()):
                new_test.write_text(
                    "import unittest\n\n\nclass SkipTests(unittest.TestCase):\n"
                    "    def test_ok(self):\n        self.assertTrue(True)\n"
                    + marker,
                    encoding="utf-8",
                )
                result = self.run_scope(
                    *self.base_args(files="src/calc.py,tests/test_skip.py")
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("skip_adicionado", result.stdout)

    def test_skip_markers_word_boundary_with_exit_calls(self):
        new_test = self.repo / "tests" / "test_exit.py"
        self.addCleanup(lambda: new_test.unlink(missing_ok=True))
        new_test.write_text(
            "import sys\nimport unittest\n\n\n"
            "class ExitTests(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        sys.exit(0)\n"
            "        exit(1)\n",
            encoding="utf-8",
        )
        result = self.run_scope(
            *self.base_args(files="src/calc.py,tests/test_exit.py")
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("skip_adicionado", result.stdout)

        new_test.write_text(
            "import unittest\n\n\n"
            "class XitTests(unittest.TestCase):\n"
            '    def test_ok(self):\n        xit("foo", lambda: None)\n',
            encoding="utf-8",
        )
        result = self.run_scope(
            *self.base_args(files="src/calc.py,tests/test_exit.py")
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("skip_adicionado", result.stdout)

    def test_custom_test_patterns_override_defaults(self):
        spec = self.repo / "spec"
        spec.mkdir()
        test_file = spec / "check.py"
        test_file.write_text(
            "def test_a():\n    assert True\n", encoding="utf-8"
        )
        self._git("add", "spec/check.py")
        self._git("commit", "-q", "-m", "spec")
        baseline = self._git("rev-parse", "HEAD").stdout.strip()
        test_file.write_text("def test_a():\n    pass\n", encoding="utf-8")
        args = [
            "--repo",
            str(self.repo),
            "--baseline",
            baseline,
            "--files",
            "src/calc.py,spec/check.py",
            "--tests",
            "spec/**",
        ]
        result = self.run_scope(*args)
        self.assertEqual(result.returncode, 2)
        self.assertIn("teste_enfraquecido", result.stdout)

    def test_red_approved_when_test_fails_on_baseline(self):
        new_test = self.repo / "tests" / "test_new_feature.py"
        new_test.write_text(
            "import unittest\n\nfrom src import calc\n\n\n"
            "class NewFeatureTests(unittest.TestCase):\n"
            "    def test_multiply(self):\n"
            "        self.assertEqual(calc.multiply(2, 3), 6)\n",
            encoding="utf-8",
        )
        calc = self.repo / "src" / "calc.py"
        calc.write_text(
            "def add(a, b):\n    return a + b\n\n\n"
            "def multiply(a, b):\n    return a * b\n",
            encoding="utf-8",
        )
        result = self.run_scope(
            *self.base_args(
                files="src/calc.py,tests/test_new_feature.py",
                extra=[
                    "--red",
                    f"{sys.executable} -m unittest tests/test_new_feature.py -q",
                ],
            )
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calc.read_text(encoding="utf-8").count("multiply"), 1)
        self.assertTrue(new_test.exists())
        worktrees = self._git_ok("worktree", "list", "--porcelain").stdout
        self.assertEqual(worktrees.count("worktree "), 1)

    def test_red_rejected_when_test_passes_on_baseline(self):
        new_test = self.repo / "tests" / "test_trivial.py"
        new_test.write_text(
            "import unittest\n\n\nclass TrivialTests(unittest.TestCase):\n"
            "    def test_trivial(self):\n        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        result = self.run_scope(
            *self.base_args(
                files="src/calc.py,tests/test_trivial.py",
                extra=[
                    "--red",
                    f"{sys.executable} -m unittest tests/test_trivial.py -q",
                ],
            )
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn(
            "testes novos passam sem a implementação (não testam nada)",
            result.stdout,
        )
        worktrees = self._git_ok("worktree", "list", "--porcelain").stdout
        self.assertEqual(worktrees.count("worktree "), 1)

    def test_red_cleans_worktree_even_when_command_fails(self):
        calc = self.repo / "src" / "calc.py"
        calc.write_text(
            "def add(a, b):\n    return a + b + 1\n", encoding="utf-8"
        )
        new_test = self.repo / "tests" / "test_fail_cmd.py"
        new_test.write_text(
            "import neexistente_modulo\n", encoding="utf-8"
        )
        result = self.run_scope(
            *self.base_args(
                files="src/calc.py,tests/test_fail_cmd.py",
                extra=["--red", f"{sys.executable} -c 'raise SystemExit(3)'"],
            )
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            calc.read_text(encoding="utf-8"), "def add(a, b):\n    return a + b + 1\n"
        )
        self.assertTrue(new_test.exists())
        self.assertEqual(
            self._git_ok("rev-parse", "HEAD").stdout.strip(), self.baseline
        )
        worktrees = self._git_ok("worktree", "list", "--porcelain").stdout
        self.assertEqual(worktrees.count("worktree "), 1)

    def test_invalid_repo_and_baseline_exit_code_2(self):
        result = self.run_scope(
            "--repo",
            str(Path(self.tmp.name) / "missing"),
            "--baseline",
            self.baseline,
            "--files",
            "src/calc.py",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("ERRO", result.stderr)

        result = self.run_scope(
            "--repo",
            str(self.repo),
            "--baseline",
            "deadbeefdeadbeef",
            "--files",
            "src/calc.py",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("baseline inválido", result.stderr)


if __name__ == "__main__":
    unittest.main()
