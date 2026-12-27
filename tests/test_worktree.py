import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKTREE_PY = REPO_ROOT / "skill" / "scripts" / "worktree.py"


def git(repo: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
    return result


def init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    git(repo, "config", "user.name", "Test Bot")
    git(repo, "config", "user.email", "test@example.com")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    (repo / "shared.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "init", check=True)


class WorktreeManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.base_dir = self.root / "worktrees"
        init_repo(self.repo)
        self.baseline = git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(WORKTREE_PY), *args],
            capture_output=True,
            text=True,
        )

    def create(self, slice_id="t4", baseline=None):
        result = self.run_cli(
            "create",
            "--repo", str(self.repo),
            "--id", slice_id,
            "--baseline", baseline or self.baseline,
            "--base-dir", str(self.base_dir),
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def status(self, slice_id="t4"):
        result = self.run_cli(
            "status",
            "--repo", str(self.repo),
            "--id", slice_id,
            "--base-dir", str(self.base_dir),
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def commit_in(self, worktree: Path, filename: str, content: str, message: str):
        (worktree / filename).write_text(content, encoding="utf-8")
        git(worktree, "add", filename)
        out = git(worktree, "commit", "-m", message)
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_create_worktree_outside_repo_on_branch(self):
        payload = self.create()
        self.assertEqual(payload["id"], "t4")
        self.assertEqual(payload["branch"], "hw/t4")
        self.assertEqual(payload["baseline"], self.baseline)
        path = Path(payload["path"])
        self.assertTrue(path.is_dir())
        self.assertFalse(str(path).startswith(str(self.repo)))
        self.assertIn(str(self.base_dir), str(path))
        branch = git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        self.assertEqual(branch, "hw/t4")
        head = git(path, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(head, self.baseline)
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout.strip(), "")

    def test_create_appends_commandcode_to_exclude(self):
        self.create()
        exclude = self.repo / ".git" / "info" / "exclude"
        self.assertTrue(exclude.is_file())
        lines = [l.strip() for l in exclude.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines.count(".commandcode/"), 1)
        # second call must not duplicate
        self.create("t4b")
        lines = [l.strip() for l in exclude.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines.count(".commandcode/"), 1)

    def test_create_rejects_invalid_id(self):
        result = self.run_cli(
            "create",
            "--repo", str(self.repo),
            "--id", "bad/id",
            "--baseline", self.baseline,
            "--base-dir", str(self.base_dir),
            "--json",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid id", result.stderr)

    def test_status_clean_then_dirty_and_commits_ahead(self):
        payload = self.create()
        status = self.status()
        self.assertTrue(status["exists"])
        self.assertTrue(status["clean"])
        self.assertEqual(status["commits_ahead"], 0)
        self.assertEqual(status["changed_files"], [])
        self.assertEqual(status["branch"], "hw/t4")
        self.assertEqual(status["path"], payload["path"])

        path = Path(payload["path"])
        (path / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
        status = self.status()
        self.assertFalse(status["clean"])
        self.assertIn("dirty.txt", status["changed_files"])

        self.commit_in(path, "feature.txt", "hello\n", "add feature")
        (path / "dirty.txt").unlink()
        status = self.status()
        self.assertTrue(status["clean"])
        self.assertEqual(status["commits_ahead"], 1)
        self.assertIn("feature.txt", status["changed_files"])

    def test_status_missing_worktree(self):
        status = self.status("ghost")
        self.assertFalse(status["exists"])
        self.assertFalse(status["clean"])
        self.assertEqual(status["commits_ahead"], 0)

    def test_integrate_cherry_pick_clean(self):
        payload = self.create()
        path = Path(payload["path"])
        self.commit_in(path, "feature.txt", "hello\n", "add feature")
        self.commit_in(path, "second.txt", "second\n", "add second")

        result = self.run_cli(
            "integrate",
            "--repo", str(self.repo),
            "--id", "t4",
            "--baseline", self.baseline,
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["status"], "integrated")
        self.assertEqual(out["id"], "t4")
        self.assertEqual(out["branch"], "hw/t4")
        self.assertEqual(out["strategy"], "cherry-pick")
        self.assertEqual(out["head"], git(self.repo, "rev-parse", "HEAD").stdout.strip())
        self.assertEqual(
            (self.repo / "feature.txt").read_text(encoding="utf-8"), "hello\n"
        )
        self.assertEqual(
            (self.repo / "second.txt").read_text(encoding="utf-8"), "second\n"
        )
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout.strip(), "")

    def test_integrate_requires_clean_main_repo(self):
        payload = self.create()
        self.commit_in(Path(payload["path"]), "feature.txt", "hello\n", "add feature")
        (self.repo / "uncommitted.txt").write_text("x\n", encoding="utf-8")
        result = self.run_cli(
            "integrate",
            "--repo", str(self.repo),
            "--id", "t4",
            "--baseline", self.baseline,
            "--json",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("dirty", result.stderr)
        (self.repo / "uncommitted.txt").unlink()

    def test_integrate_conflict_aborts_clean_and_exits_two(self):
        payload = self.create()
        path = Path(payload["path"])
        (path / "shared.txt").write_text("line1\nWORKTREE\nline3\n", encoding="utf-8")
        git(path, "add", "shared.txt")
        self.assertEqual(git(path, "commit", "-m", "wt change").returncode, 0)

        (self.repo / "shared.txt").write_text("line1\nMAIN\nline3\n", encoding="utf-8")
        git(self.repo, "add", "shared.txt")
        self.assertEqual(git(self.repo, "commit", "-m", "main change").returncode, 0)
        main_head = git(self.repo, "rev-parse", "HEAD").stdout.strip()

        result = self.run_cli(
            "integrate",
            "--repo", str(self.repo),
            "--id", "t4",
            "--baseline", self.baseline,
            "--json",
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["status"], "conflict")
        self.assertIn("shared.txt", out["files"])
        self.assertEqual(out["branch"], "hw/t4")

        self.assertEqual(git(self.repo, "status", "--porcelain").stdout.strip(), "")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), main_head)
        self.assertEqual(
            git(self.repo, "rev-parse", "--verify", "--quiet", "CHERRY_PICK_HEAD").returncode,
            1,
        )

    def test_integrate_merge_conflict_aborts_clean(self):
        payload = self.create()
        path = Path(payload["path"])
        (path / "shared.txt").write_text("line1\nWORKTREE\nline3\n", encoding="utf-8")
        git(path, "add", "shared.txt")
        self.assertEqual(git(path, "commit", "-m", "wt change").returncode, 0)

        (self.repo / "shared.txt").write_text("line1\nMAIN\nline3\n", encoding="utf-8")
        git(self.repo, "add", "shared.txt")
        self.assertEqual(git(self.repo, "commit", "-m", "main change").returncode, 0)
        main_head = git(self.repo, "rev-parse", "HEAD").stdout.strip()

        result = self.run_cli(
            "integrate",
            "--repo", str(self.repo),
            "--id", "t4",
            "--baseline", self.baseline,
            "--strategy", "merge",
            "--json",
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["status"], "conflict")
        self.assertIn("shared.txt", out["files"])
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout.strip(), "")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), main_head)
        self.assertFalse((self.repo / ".git" / "MERGE_HEAD").exists())

    def test_cleanup_removes_worktree_and_optional_branch(self):
        payload = self.create()
        path = Path(payload["path"])
        self.assertTrue(path.is_dir())

        result = self.run_cli(
            "cleanup",
            "--repo", str(self.repo),
            "--id", "t4",
            "--base-dir", str(self.base_dir),
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertTrue(out["removed_worktree"])
        self.assertFalse(out["removed_branch"])
        self.assertFalse(path.is_dir())
        self.assertEqual(
            git(self.repo, "rev-parse", "--verify", "--quiet", "refs/heads/hw/t4").returncode,
            0,
        )

        payload2 = self.create("t5")
        result = self.run_cli(
            "cleanup",
            "--repo", str(self.repo),
            "--id", "t5",
            "--base-dir", str(self.base_dir),
            "--delete-branch",
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertTrue(out["removed_worktree"])
        self.assertTrue(out["removed_branch"])
        self.assertFalse(Path(payload2["path"]).is_dir())
        self.assertEqual(
            git(self.repo, "rev-parse", "--verify", "--quiet", "refs/heads/hw/t5").returncode,
            1,
        )

    def test_gc_removes_orphaned_hw_worktrees_with_keep(self):
        keep = self.create("keep")
        orphan = self.create("orphan")
        other = self.create("other")
        # create a non-hw worktree that must not be touched
        feature_path = self.root / "feature-wt"
        res = git(self.repo, "worktree", "add", "-b", "feature/x", str(feature_path), self.baseline)
        self.assertEqual(res.returncode, 0, res.stderr)

        result = self.run_cli(
            "gc",
            "--repo", str(self.repo),
            "--base-dir", str(self.base_dir),
            "--keep", "keep",
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertIn("orphan", out["removed"])
        self.assertIn("other", out["removed"])
        self.assertIn("keep", out["kept"])
        self.assertNotIn("keep", out["removed"])
        self.assertTrue(Path(keep["path"]).is_dir())
        self.assertFalse(Path(orphan["path"]).is_dir())
        self.assertFalse(Path(other["path"]).is_dir())
        self.assertTrue(feature_path.is_dir())

    def test_integrate_zero_commits_fails_without_allow_empty(self):
        self.create()
        result = self.run_cli(
            "integrate",
            "--repo", str(self.repo),
            "--id", "t4",
            "--baseline", self.baseline,
            "--json",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("no commits ahead of baseline", result.stderr)
        self.assertIn("hw/t4", result.stderr)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), self.baseline)

    def test_rejects_id_longer_than_64_chars(self):
        too_long = "a" * 65
        result = self.run_cli(
            "create",
            "--repo", str(self.repo),
            "--id", too_long,
            "--baseline", self.baseline,
            "--base-dir", str(self.base_dir),
            "--json",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid id", result.stderr)

    def test_allows_id_of_exactly_64_chars(self):
        exact = "a" * 64
        payload = self.create(exact)
        self.assertEqual(payload["id"], exact)

    def test_status_accepts_base_dir_flag(self):
        payload = self.create()
        status = self.status()
        self.assertEqual(status["path"], payload["path"])
        self.assertTrue(status["exists"])

    def test_status_without_base_dir_uses_default(self):
        result = self.run_cli(
            "status",
            "--repo", str(self.repo),
            "--id", "t4",
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["id"], "t4")

    def test_integrate_zero_commits_succeeds_with_allow_empty(self):
        self.create()
        result = self.run_cli(
            "integrate",
            "--repo", str(self.repo),
            "--id", "t4",
            "--baseline", self.baseline,
            "--allow-empty",
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["status"], "integrated")
        self.assertEqual(out["id"], "t4")
        self.assertEqual(out["branch"], "hw/t4")
        self.assertEqual(out["head"], self.baseline)


if __name__ == "__main__":
    unittest.main()
