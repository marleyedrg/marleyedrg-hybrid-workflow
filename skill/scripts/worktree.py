#!/usr/bin/env python3
"""Isolated Git worktree manager for Hybrid Workflow (t4)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from typing import Any

VALID_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MAX_ID_LENGTH = 64
DEFAULT_BASE_DIR = "/tmp/hw-worktrees"
DEFAULT_STRATEGY = "cherry-pick"
EXCLUDE_ENTRY = ".commandcode/"


class WorktreeError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
    )


def resolve_repo(repo: str) -> str:
    if not repo:
        raise WorktreeError("--repo is required.", code=2)
    if _git(repo, "rev-parse", "--git-dir").returncode != 0:
        raise WorktreeError(f"not a git repository: {repo}", code=2)
    out = _git(repo, "rev-parse", "--show-toplevel")
    if out.returncode == 0 and out.stdout.strip():
        return os.path.realpath(out.stdout.strip())
    return os.path.realpath(repo)


def repo_hash(repo_real: str) -> str:
    return hashlib.sha1(repo_real.encode("utf-8")).hexdigest()[:10]


def validate_id(worktree_id: str) -> str:
    if not worktree_id or not VALID_ID_RE.match(worktree_id):
        raise WorktreeError(
            f"invalid id '{worktree_id}': must match {VALID_ID_RE.pattern}", code=2
        )
    if len(worktree_id) > MAX_ID_LENGTH:
        raise WorktreeError(
            f"invalid id '{worktree_id}': must be at most {MAX_ID_LENGTH} characters", code=2
        )
    return worktree_id


def resolve_base_dir(base_dir: str | None) -> str:
    if base_dir:
        return os.path.realpath(os.path.expanduser(base_dir))
    env = os.environ.get("HYBRID_WORKTREE_DIR")
    if env:
        return os.path.realpath(os.path.expanduser(env))
    return os.path.realpath(DEFAULT_BASE_DIR)


def worktree_path(repo_real: str, worktree_id: str, base_dir: str | None) -> str:
    return os.path.join(resolve_base_dir(base_dir), repo_hash(repo_real), worktree_id)


def branch_name(worktree_id: str) -> str:
    return f"hw/{worktree_id}"


def ensure_exclude(repo_real: str) -> bool:
    """Append .commandcode/ to the repo's info/exclude when missing."""
    out = _git(repo_real, "rev-parse", "--git-path", "info/exclude")
    if out.returncode != 0:
        raise WorktreeError(f"cannot locate info/exclude: {out.stderr.strip()}", code=2)
    exclude_path = out.stdout.strip()
    if not os.path.isabs(exclude_path):
        exclude_path = os.path.join(repo_real, exclude_path)
    os.makedirs(os.path.dirname(exclude_path), exist_ok=True)
    existing = ""
    if os.path.isfile(exclude_path):
        with open(exclude_path, "r", encoding="utf-8") as fh:
            existing = fh.read()
    if EXCLUDE_ENTRY in {line.strip() for line in existing.splitlines()}:
        return False
    with open(exclude_path, "a", encoding="utf-8") as fh:
        if existing and not existing.endswith("\n"):
            fh.write("\n")
        fh.write(EXCLUDE_ENTRY + "\n")
    return True


def resolve_commit(repo_real: str, ref: str, *, code: int = 2) -> str:
    out = _git(repo_real, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if out.returncode != 0:
        raise WorktreeError(f"invalid ref '{ref}': {out.stderr.strip()}", code=code)
    return out.stdout.strip()


def _emit(payload: dict[str, Any], as_json: bool, lines: list[str] | None = None) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    elif lines:
        print("\n".join(lines))
    else:
        print(json.dumps(payload, ensure_ascii=False))


def _worktree_exists(path: str) -> bool:
    return os.path.isdir(path)


def _check_clean(repo_real: str) -> bool:
    out = _git(repo_real, "status", "--porcelain")
    if out.returncode != 0:
        raise WorktreeError(f"git status failed: {out.stderr.strip()}", code=2)
    return not out.stdout.strip()


def _changed_files_in(repo_real: str, baseline: str, branch: str, path: str) -> list[str]:
    files: set[str] = set()
    out = _git(repo_real, "diff", "--name-only", baseline, branch)
    if out.returncode == 0:
        files.update(line.strip() for line in out.stdout.splitlines() if line.strip())
    status = _git(path, "status", "--porcelain")
    if status.returncode == 0:
        for line in status.stdout.splitlines():
            if len(line) >= 3:
                files.add(line[3:].strip())
    return sorted(files)


def _commits_ahead(repo_real: str, baseline: str, branch: str) -> int:
    out = _git(repo_real, "rev-list", "--count", f"{baseline}..{branch}")
    if out.returncode != 0:
        return 0
    try:
        return int(out.stdout.strip())
    except ValueError:
        return 0


def cmd_create(args: argparse.Namespace) -> int:
    repo_real = resolve_repo(args.repo)
    worktree_id = validate_id(args.id)
    baseline = resolve_commit(repo_real, args.baseline)
    path = worktree_path(repo_real, worktree_id, args.base_dir)
    branch = branch_name(worktree_id)

    if _worktree_exists(path):
        raise WorktreeError(f"worktree path already exists: {path}", code=2)
    if _git(repo_real, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0:
        raise WorktreeError(f"branch already exists: {branch}", code=2)

    os.makedirs(os.path.dirname(path), exist_ok=True)
    out = _git(repo_real, "worktree", "add", "-b", branch, path, baseline)
    if out.returncode != 0:
        raise WorktreeError(f"git worktree add failed: {out.stderr.strip()}", code=2)
    ensure_exclude(repo_real)

    payload = {"id": worktree_id, "branch": branch, "path": path, "baseline": baseline}
    _emit(
        payload,
        args.json,
        [f"created {worktree_id}: {path} (branch={branch}, baseline={baseline})"],
    )
    return 0


def _status_baseline(repo_real: str, path: str, branch: str, baseline: str | None) -> str:
    if baseline:
        return resolve_commit(repo_real, baseline)
    mb = _git(repo_real, "merge-base", "HEAD", branch)
    if mb.returncode == 0 and mb.stdout.strip():
        return mb.stdout.strip()
    head = _git(path, "rev-parse", "HEAD")
    return head.stdout.strip() if head.returncode == 0 else "HEAD"


def cmd_status(args: argparse.Namespace) -> int:
    repo_real = resolve_repo(args.repo)
    worktree_id = validate_id(args.id)
    path = worktree_path(repo_real, worktree_id, args.base_dir)
    branch = branch_name(worktree_id)

    exists = _worktree_exists(path)
    clean = False
    commits_ahead = 0
    changed_files: list[str] = []
    if exists:
        clean = _check_clean(path)
        baseline = _status_baseline(repo_real, path, branch, args.baseline)
        commits_ahead = _commits_ahead(repo_real, baseline, branch)
        changed_files = _changed_files_in(repo_real, baseline, branch, path)

    payload = {
        "id": worktree_id,
        "branch": branch,
        "path": path,
        "exists": exists,
        "clean": clean,
        "commits_ahead": commits_ahead,
        "changed_files": changed_files,
    }
    _emit(
        payload,
        args.json,
        [
            f"{worktree_id}: exists={exists} clean={clean} "
            f"commits_ahead={commits_ahead} path={path}"
        ],
    )
    return 0


def _conflict_files(repo_real: str) -> list[str]:
    out = _git(repo_real, "diff", "--name-only", "--diff-filter=U")
    files = [line.strip() for line in out.stdout.splitlines() if line.strip()]
    if not files:
        out = _git(repo_real, "status", "--porcelain")
        for line in out.stdout.splitlines():
            if line[:2] in ("UU", "AA", "DD", "AU", "UA", "DU", "UD"):
                files.append(line[3:].strip())
    return files


def _abort_and_verify(repo_real: str, strategy: str) -> bool:
    if strategy == "cherry-pick":
        _git(repo_real, "cherry-pick", "--abort")
    elif strategy == "merge":
        _git(repo_real, "merge", "--abort")
    return _check_clean(repo_real)


def cmd_integrate(args: argparse.Namespace) -> int:
    repo_real = resolve_repo(args.repo)
    worktree_id = validate_id(args.id)
    branch = branch_name(worktree_id)
    strategy = args.strategy or DEFAULT_STRATEGY

    if not _check_clean(repo_real):
        raise WorktreeError("dirty main repository: commit or stash before integrate", code=2)

    resolve_commit(repo_real, branch, code=2)

    commits: list[str] = []
    if args.baseline:
        baseline = resolve_commit(repo_real, args.baseline)
        rng = f"{baseline}..{branch}"
    else:
        mb = _git(repo_real, "merge-base", "HEAD", branch)
        if mb.returncode != 0:
            raise WorktreeError(
                f"cannot compute merge-base with {branch}: {mb.stderr.strip()}", code=2
            )
        rng = f"{mb.stdout.strip()}..{branch}"

    rev_out = _git(repo_real, "rev-list", "--reverse", rng)
    if rev_out.returncode != 0:
        raise WorktreeError(f"failed to list commits: {rev_out.stderr.strip()}", code=2)
    commits = [c.strip() for c in rev_out.stdout.splitlines() if c.strip()]

    if not commits and not args.allow_empty:
        raise WorktreeError(
            f"no commits ahead of baseline on {branch}", code=1
        )

    if not commits:
        head = resolve_commit(repo_real, "HEAD")
        payload = {
            "status": "integrated",
            "id": worktree_id,
            "branch": branch,
            "strategy": strategy,
            "head": head,
        }
        _emit(payload, args.json, [f"integrated {worktree_id} (no new commits)"])
        return 0

    if strategy == "cherry-pick":
        result = _git(repo_real, "cherry-pick", *commits)
    else:
        result = _git(repo_real, "merge", "--no-edit", branch)
    if result.returncode != 0:
        files = _conflict_files(repo_real)
        clean = _abort_and_verify(repo_real, strategy)
        payload = {
            "status": "conflict",
            "id": worktree_id,
            "branch": branch,
            "strategy": strategy,
            "clean": clean,
            "files": files,
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(
                f"conflict integrating {worktree_id}; aborted (clean={clean}); "
                f"files={', '.join(files) or '-'}",
                file=sys.stderr,
            )
        return 2

    head = resolve_commit(repo_real, "HEAD")
    payload = {
        "status": "integrated",
        "id": worktree_id,
        "branch": branch,
        "strategy": strategy,
        "head": head,
    }
    _emit(payload, args.json, [f"integrated {worktree_id} -> {head}"])
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    repo_real = resolve_repo(args.repo)
    worktree_id = validate_id(args.id)
    path = worktree_path(repo_real, worktree_id, args.base_dir)
    branch = branch_name(worktree_id)

    removed_worktree = False
    if _worktree_exists(path):
        out = _git(repo_real, "worktree", "remove", "--force", path)
        if out.returncode != 0:
            raise WorktreeError(
                f"git worktree remove failed: {out.stderr.strip()}", code=2
            )
        removed_worktree = True

    removed_branch = False
    if args.delete_branch:
        if _git(repo_real, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0:
            out = _git(repo_real, "branch", "-D", branch)
            if out.returncode != 0:
                raise WorktreeError(
                    f"git branch -D failed: {out.stderr.strip()}", code=2
                )
            removed_branch = True

    _git(repo_real, "worktree", "prune")
    payload = {
        "status": "cleaned",
        "id": worktree_id,
        "branch": branch,
        "path": path,
        "removed_worktree": removed_worktree,
        "removed_branch": removed_branch,
    }
    _emit(
        payload,
        args.json,
        [f"cleaned {worktree_id} (worktree={removed_worktree}, branch={removed_branch})"],
    )
    return 0


def _list_worktrees(repo_real: str) -> list[dict[str, str]]:
    out = _git(repo_real, "worktree", "list", "--porcelain")
    if out.returncode != 0:
        raise WorktreeError(f"git worktree list failed: {out.stderr.strip()}", code=2)
    entries: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for raw in out.stdout.splitlines():
        line = raw.strip()
        if not line:
            if current:
                entries.append(current)
                current = {}
            continue
        if line.startswith("worktree "):
            current["path"] = line[len("worktree "):].strip()
        elif line.startswith("branch "):
            ref = line[len("branch "):].strip()
            if ref.startswith("refs/heads/"):
                ref = ref[len("refs/heads/"):]
            current["branch"] = ref
        elif line.startswith("HEAD "):
            current["head"] = line[len("HEAD "):].strip()
        elif line.startswith("bare"):
            current["bare"] = "true"
        elif line.startswith("detached"):
            current["detached"] = "true"
    if current:
        entries.append(current)
    return entries


def cmd_gc(args: argparse.Namespace) -> int:
    repo_real = resolve_repo(args.repo)
    keep = {item.strip() for item in args.keep.split(",") if item.strip()} if args.keep else set()

    _git(repo_real, "worktree", "prune")

    removed: list[str] = []
    kept: list[str] = []
    errors: list[str] = []
    for entry in _list_worktrees(repo_real):
        branch = entry.get("branch", "")
        if not branch.startswith("hw/"):
            continue
        worktree_id = branch[len("hw/"):]
        if worktree_id in keep:
            kept.append(worktree_id)
            continue
        out = _git(repo_real, "worktree", "remove", "--force", entry["path"])
        if out.returncode != 0:
            errors.append(f"{worktree_id}: {out.stderr.strip()}")
            continue
        removed.append(worktree_id)

    _git(repo_real, "worktree", "prune")
    payload = {"status": "gc", "removed": removed, "kept": kept, "errors": errors}
    _emit(
        payload,
        args.json,
        [f"gc removed={', '.join(removed) or '-'} kept={', '.join(kept) or '-'}"],
    )
    return 0 if not errors else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Isolated Git worktree manager for Hybrid Workflow."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create", help="Create an isolated worktree for a slice.")
    p_create.add_argument("--repo", required=True)
    p_create.add_argument("--id", required=True)
    p_create.add_argument("--baseline", required=True)
    p_create.add_argument("--base-dir", default=None)
    p_create.add_argument("--json", action="store_true")
    p_create.set_defaults(func=cmd_create)

    p_status = sub.add_parser("status", help="Report worktree state.")
    p_status.add_argument("--repo", required=True)
    p_status.add_argument("--id", required=True)
    p_status.add_argument("--base-dir", default=None)
    p_status.add_argument("--baseline", default=None)
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=cmd_status)

    p_integrate = sub.add_parser("integrate", help="Integrate a slice branch into main.")
    p_integrate.add_argument("--repo", required=True)
    p_integrate.add_argument("--id", required=True)
    p_integrate.add_argument("--baseline", default=None)
    p_integrate.add_argument(
        "--strategy", choices=("cherry-pick", "merge"), default=DEFAULT_STRATEGY
    )
    p_integrate.add_argument("--allow-empty", action="store_true")
    p_integrate.add_argument("--json", action="store_true")
    p_integrate.set_defaults(func=cmd_integrate)

    p_cleanup = sub.add_parser("cleanup", help="Remove a slice worktree (and optionally branch).")
    p_cleanup.add_argument("--repo", required=True)
    p_cleanup.add_argument("--id", required=True)
    p_cleanup.add_argument("--base-dir", default=None)
    p_cleanup.add_argument("--delete-branch", action="store_true")
    p_cleanup.add_argument("--json", action="store_true")
    p_cleanup.set_defaults(func=cmd_cleanup)

    p_gc = sub.add_parser("gc", help="Remove orphaned hw/* worktrees.")
    p_gc.add_argument("--repo", required=True)
    p_gc.add_argument("--base-dir", default=None)
    p_gc.add_argument("--keep", default="")
    p_gc.add_argument("--json", action="store_true")
    p_gc.set_defaults(func=cmd_gc)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except WorktreeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    raise SystemExit(main())
