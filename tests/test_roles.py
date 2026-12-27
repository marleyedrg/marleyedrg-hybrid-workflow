import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ROLES_PY = REPO_ROOT / "skill" / "scripts" / "roles.py"
ROLES_JSON = REPO_ROOT / "skill" / "roles" / "roles.json"

sys.path.insert(0, str(REPO_ROOT / "skill" / "scripts"))
import roles  # noqa: E402


class RolesRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.builtin_dir = REPO_ROOT / "skill" / "roles"
        self.user_dir = Path(self.tmp.name) / "user_roles"
        self.user_dir.mkdir()
        self.skill_builtin = Path(self.tmp.name) / "builtin_roles"
        self.skill_builtin.mkdir()
        (self.skill_builtin / "roles.json").write_text(
            ROLES_JSON.read_text(encoding="utf-8"), encoding="utf-8"
        )
        for skill in ("backend", "ui", "tests", "refactor", "reviewer"):
            (self.skill_builtin / skill).mkdir()

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROLES_PY), *args],
            capture_output=True,
            text=True,
        )

    def test_roles_json_schema_v1(self):
        data = json.loads(ROLES_JSON.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        for name in ("default", "backend", "ui", "tests", "refactor", "reviewer"):
            self.assertIn(name, data["roles"])
            spec = data["roles"][name]
            for key in ("description", "worker", "model", "effort", "skill", "read_only"):
                self.assertIn(key, spec)
        self.assertIsNone(data["roles"]["default"]["model"])
        self.assertTrue(data["roles"]["reviewer"]["read_only"])

    def test_resolve_builtin_roles(self):
        expected = {
            "default": ("deepseek/deepseek-v4.1-flash", "off", None, False),
            "backend": ("deepseek/deepseek-v4.1-flash", "low", "backend", False),
            "ui": ("meta/muse-ember-1.1", "low", "ui", False),
            "tests": ("deepseek/deepseek-v4.1-flash", "low", "tests", False),
            "refactor": ("meta/muse-ember-1.1", "off", "refactor", False),
            "reviewer": ("deepseek/deepseek-v4.1-flash", "medium", "reviewer", True),
        }
        for name, (model, effort, skill, read_only) in expected.items():
            resolved = roles.resolve_role(
                name,
                mode="normal",
                builtin_dir=self.skill_builtin,
                user_dir=self.user_dir,
                env={},
            )
            self.assertEqual(resolved["role"], name)
            self.assertEqual(resolved["worker"], "deepseek")
            self.assertEqual(resolved["model"], model)
            self.assertEqual(resolved["effort"], effort)
            self.assertEqual(resolved["read_only"], read_only)
            if skill:
                self.assertEqual(resolved["skill_dir"], str(self.skill_builtin / skill))

    def test_default_mode_ef(self):
        resolved = roles.resolve_role(
            "default",
            mode="ef",
            builtin_dir=self.builtin_dir,
            user_dir=self.user_dir,
            env={},
        )
        self.assertEqual(resolved["model"], "meta/muse-ember-1.1")
        self.assertEqual(resolved["effort"], "low")

    def test_default_mode_normal_env_model(self):
        resolved = roles.resolve_role(
            "default",
            mode="normal",
            builtin_dir=self.builtin_dir,
            user_dir=self.user_dir,
            env={"HYBRID_NORMAL_MODEL": "custom/model"},
        )
        self.assertEqual(resolved["model"], "custom/model")
        self.assertEqual(resolved["effort"], "off")

    def test_env_override_precedence_backend(self):
        resolved = roles.resolve_role(
            "backend",
            mode="normal",
            builtin_dir=self.builtin_dir,
            user_dir=self.user_dir,
            env={
                "HYBRID_ROLE_BACKEND_MODEL": "env/model",
                "HYBRID_ROLE_BACKEND_EFFORT": "high",
                "HYBRID_ROLE_BACKEND_WORKER": "codex",
            },
        )
        self.assertEqual(resolved["model"], "env/model")
        self.assertEqual(resolved["effort"], "high")
        self.assertEqual(resolved["worker"], "codex")

    def test_user_override_dir_overrides_builtin(self):
        override_dir = Path(self.tmp.name) / "overrides"
        override_dir.mkdir()
        (override_dir / "backend").mkdir()
        (override_dir / "roles.json").write_text(
            json.dumps({
                "version": 1,
                "roles": {
                    "backend": {
                        "description": "overridden",
                        "worker": "deepseek",
                        "model": "override/model",
                        "effort": "high",
                        "skill": "backend",
                        "read_only": False,
                    }
                },
            }),
            encoding="utf-8",
        )
        registry = roles.load_registry(builtin_dir=self.builtin_dir, user_dir=override_dir)
        self.assertEqual(registry["backend"]["model"], "override/model")
        # builtin role not overridden still present
        self.assertIn("ui", registry)

        resolved = roles.resolve_role(
            "backend",
            mode="normal",
            builtin_dir=self.builtin_dir,
            user_dir=override_dir,
            env={},
        )
        self.assertEqual(resolved["model"], "override/model")
        self.assertEqual(resolved["effort"], "high")
        self.assertEqual(resolved["skill_dir"], str(override_dir / "backend"))

    def test_user_override_new_role(self):
        override_dir = Path(self.tmp.name) / "overrides2"
        override_dir.mkdir()
        (override_dir / "roles.json").write_text(
            json.dumps({
                "version": 1,
                "roles": {
                    "auditor": {
                        "description": "custom auditor",
                        "worker": "codex",
                        "model": "meta/auditor",
                        "effort": "medium",
                        "skill": None,
                        "read_only": True,
                    }
                },
            }),
            encoding="utf-8",
        )
        resolved = roles.resolve_role(
            "auditor",
            mode="normal",
            builtin_dir=self.builtin_dir,
            user_dir=override_dir,
            env={},
        )
        self.assertEqual(resolved["role"], "auditor")
        self.assertEqual(resolved["worker"], "codex")
        self.assertEqual(resolved["model"], "meta/auditor")
        self.assertEqual(resolved["effort"], "medium")
        self.assertIsNone(resolved["skill_dir"])
        self.assertTrue(resolved["read_only"])

    def test_list_roles_returns_all(self):
        listed = roles.list_roles(builtin_dir=self.builtin_dir, user_dir=self.user_dir)
        names = {item["role"] for item in listed}
        for name in ("default", "backend", "ui", "tests", "refactor", "reviewer"):
            self.assertIn(name, names)

    def test_unknown_role_exit_two_and_lists_valid(self):
        result = self.run_cli(
            "resolve", "does-not-exist",
            "--builtin-dir", str(self.builtin_dir),
            "--user-dir", str(self.user_dir),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown role", result.stderr)
        for name in ("default", "backend", "ui", "tests", "refactor", "reviewer"):
            self.assertIn(name, result.stderr)

    def test_cli_resolve_json_keys(self):
        result = self.run_cli(
            "resolve", "reviewer",
            "--mode", "ef",
            "--builtin-dir", str(self.builtin_dir),
            "--user-dir", str(self.user_dir),
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(
            set(payload.keys()),
            {"role", "worker", "model", "effort", "skill_dir", "read_only"},
        )
        self.assertEqual(payload["role"], "reviewer")
        self.assertEqual(payload["model"], "deepseek/deepseek-v4.1-flash")
        self.assertEqual(payload["effort"], "medium")
        self.assertTrue(payload["read_only"])

    def test_cli_resolve_default_mode_ef_json(self):
        result = self.run_cli(
            "resolve", "default",
            "--mode", "ef",
            "--builtin-dir", str(self.builtin_dir),
            "--user-dir", str(self.user_dir),
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["model"], "meta/muse-ember-1.1")
        self.assertEqual(payload["effort"], "low")

    def test_cli_list_json(self):
        result = self.run_cli(
            "list",
            "--builtin-dir", str(self.builtin_dir),
            "--user-dir", str(self.user_dir),
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        names = {item["role"] for item in payload}
        self.assertIn("backend", names)


if __name__ == "__main__":
    unittest.main()
