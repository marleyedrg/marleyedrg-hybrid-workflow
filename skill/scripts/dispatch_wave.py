#!/usr/bin/env python3
"""Parallel wave orchestrator for Hybrid Workflow (t7).

Composes worktree.py, queue.py, and herdr-dispatch to dispatch a conflict-free
wave of ready slices in isolated worktrees and poll them to completion.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DISPATCH_BIN = os.path.normpath(os.path.join(SCRIPT_DIR, "..", "..", "bin", "herdr-dispatch"))
DEFAULT_HERDR_BIN = "herdr"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
ERROR_RE = re.compile(
    r"(?i)\b(error|exception|traceback|failed|failure|fatal|panic|timeout|"
    r"timed out|denied|not found|invalid|assert)\b"
)
DIGITS_RE = re.compile(r"\d+")


class WaveError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def _run(cmd: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return _run(["git", "-C", repo, *args])


def _script_path(name: str, override: str | None) -> str:
    if override:
        return override
    return os.path.join(SCRIPT_DIR, name)


def resolve_baseline(repo: str) -> str:
    if not repo:
        raise WaveError("--repo is required.", code=2)
    if _git(repo, "rev-parse", "--git-dir").returncode != 0:
        raise WaveError(f"not a git repository: {repo}", code=2)
    status = _git(repo, "status", "--porcelain")
    if status.returncode != 0:
        raise WaveError(f"git status failed: {status.stderr.strip()}", code=2)
    if status.stdout.strip():
        raise WaveError("dirty main repository: commit or stash before dispatch", code=2)
    head = _git(repo, "rev-parse", "HEAD")
    if head.returncode != 0:
        raise WaveError(f"cannot resolve baseline: {head.stderr.strip()}", code=2)
    return head.stdout.strip()


def select_slices(
    *,
    ids: str | None,
    auto: bool,
    max_wave: int,
    state: str,
    queue_py: str,
) -> list[str]:
    if auto:
        cmd = [sys.executable, queue_py, "ready", "--max", str(max_wave), "--json"]
        proc = _run(cmd, env={**os.environ, "HYBRID_QUEUE_STATE": state})
        if proc.returncode != 0:
            raise WaveError(f"queue.py ready failed: {proc.stderr.strip()}", code=2)
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise WaveError(f"invalid queue.py ready output: {exc}", code=2)
        wave = payload.get("wave", [])
        return [entry["id"] for entry in wave if isinstance(entry, dict) and entry.get("id")]
    if ids:
        parsed = [part.strip() for part in ids.split(",") if part.strip()]
        if len(parsed) > max_wave:
            raise WaveError(f"--ids lists {len(parsed)} slices but --max is {max_wave}", code=2)
        return parsed
    raise WaveError("select slices with --ids or --auto", code=2)


def queue_item(state: str, item_id: str, queue_py: str) -> dict[str, Any]:
    cmd = [sys.executable, queue_py, "status", "--json"]
    proc = _run(cmd, env={**os.environ, "HYBRID_QUEUE_STATE": state})
    if proc.returncode != 0:
        raise WaveError(f"queue.py status failed: {proc.stderr.strip()}", code=2)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise WaveError(f"invalid queue.py status output: {exc}", code=2)
    for item in data.get("items", []):
        if item.get("id") == item_id:
            return item
    raise WaveError(f"slice '{item_id}' not found in queue", code=2)


def create_worktree(
    *, repo: str, slice_id: str, baseline: str, base_dir: str | None, worktree_py: str
) -> dict[str, Any]:
    cmd = [
        sys.executable, worktree_py, "create",
        "--repo", repo, "--id", slice_id, "--baseline", baseline, "--json",
    ]
    if base_dir:
        cmd += ["--base-dir", base_dir]
    proc = _run(cmd)
    if proc.returncode != 0:
        raise WaveError(proc.stderr.strip() or "worktree.py create failed", code=proc.returncode or 1)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise WaveError(f"invalid worktree.py create output: {exc}", code=1)


def start_item(
    *,
    state: str,
    repo: str,
    slice_id: str,
    worktree: str,
    branch: str,
    baseline: str,
    role: str,
    queue_py: str,
) -> subprocess.CompletedProcess:
    cmd = [
        sys.executable, queue_py, "start",
        "--id", slice_id, "--mode", "parallel",
        "--worktree", worktree, "--branch", branch,
        "--baseline", baseline, "--role", role, "--repo", repo,
    ]
    return _run(cmd, env={**os.environ, "HYBRID_QUEUE_STATE": state})


def build_prompt(*, state: str, slice_id: str, plan: str, queue_py: str) -> str:
    cmd = [
        sys.executable, queue_py, "show",
        "--id", slice_id, "--prompt", "--plan", plan,
    ]
    proc = _run(cmd, env={**os.environ, "HYBRID_QUEUE_STATE": state})
    if proc.returncode != 0:
        raise WaveError(proc.stderr.strip() or "queue.py show failed", code=proc.returncode or 1)
    return proc.stdout


def spawn_dispatch(
    *,
    dispatch_bin: str,
    slice_id: str,
    role: str,
    done_file: str,
    worktree: str,
    prompt: str,
    worker_index: int,
) -> str:
    use_shell = dispatch_bin.endswith((".sh", ".bash"))
    cmd = [
        dispatch_bin,
        "--role", role,
        "--name", f"{slice_id}-{role}",
        "--done-file", done_file,
        worktree,
        prompt,
    ]
    if use_shell:
        cmd = ["bash", *cmd]
    env = {
        **os.environ,
        "HW_WORKER_INDEX": str(worker_index),
        "HYBRID_WORKER_INDEX": str(worker_index),
    }
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    except OSError as exc:
        raise WaveError(f"failed to spawn dispatch: {exc}", code=1)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise WaveError(f"dispatch failed (exit {proc.returncode}): {detail}", code=proc.returncode or 1)
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        raise WaveError("dispatch did not return a pane id", code=1)
    return lines[0]


def detect_watchdog_reason(pane_text: str, *, last_seen: str, last_change: float, now: float, stall: float) -> str:
    text = ANSI_RE.sub("", pane_text)
    lines = [re.sub(r"\s+", " ", line.strip()) for line in text.replace("\r", "").splitlines()]
    lines = [line for line in lines if line]
    counts: collections.Counter[str] = collections.Counter()
    for line in lines:
        if ERROR_RE.search(line):
            counts[DIGITS_RE.sub("#", line)] += 1
    for key, count in counts.items():
        if count >= 2:
            return f"repetitive error loop (>=2) x{count}: {key[:160]}"
    if last_seen and pane_text == last_seen and (now - last_change) > stall:
        return f"critical stall: pane unchanged for {int(now - last_change)}s (> {stall}s)"
    return ""


def read_pane(herdr_bin: str, pane_id: str) -> str:
    use_shell = herdr_bin.endswith((".sh", ".bash"))
    cmd = [herdr_bin, "pane", "read", pane_id, "--source", "recent", "--lines", "40"]
    if use_shell:
        cmd = ["bash", *cmd]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        return ""
    return proc.stdout


def close_pane(herdr_bin: str, pane_id: str) -> None:
    use_shell = herdr_bin.endswith((".sh", ".bash"))
    for sub, *extra in (("send-keys", pane_id, "C-c"), ("close", pane_id)):
        cmd = [herdr_bin, "pane", sub, *extra]
        if use_shell:
            cmd = ["bash", *cmd]
        subprocess.run(cmd, capture_output=True, text=True)


def poll_wave(
    entries: list[dict[str, Any]],
    *,
    deadline: float,
    watchdog: bool,
    watchdog_interval: float,
    watchdog_stall: float,
    herdr_bin: str,
    close_on_finish: bool,
) -> None:
    while any(entry["state"] == "polling" for entry in entries):
        now = time.time()
        for entry in entries:
            if entry["state"] != "polling":
                continue
            done_file = entry["done_file"]
            if done_file and os.path.exists(done_file) and os.path.getsize(done_file) > 0:
                entry["state"] = "done"
                entry["exit_code"] = 0
                entry["reason"] = "completed"
                entry["report"] = read_pane(herdr_bin, entry["pane_id"]) or None
                if close_on_finish:
                    close_pane(herdr_bin, entry["pane_id"])
                continue
            if now >= deadline:
                entry["state"] = "timeout"
                entry["exit_code"] = 124
                entry["reason"] = f"timed out after {int(now - entry['started'])}s"
                close_pane(herdr_bin, entry["pane_id"])
                continue
            if watchdog and now >= entry["watchdog_next"]:
                entry["watchdog_next"] = now + watchdog_interval
                pane_text = read_pane(herdr_bin, entry["pane_id"])
                reason = detect_watchdog_reason(
                    pane_text,
                    last_seen=entry["last_seen"],
                    last_change=entry["last_change"],
                    now=now,
                    stall=watchdog_stall,
                )
                if reason:
                    entry["state"] = "watchdog"
                    entry["exit_code"] = 125
                    entry["reason"] = reason
                    entry["report"] = pane_text or None
                    close_pane(herdr_bin, entry["pane_id"])
                    continue
                if not entry["last_seen"]:
                    entry["last_seen"] = pane_text
                    entry["last_change"] = now
                elif pane_text != entry["last_seen"]:
                    entry["last_seen"] = pane_text
                    entry["last_change"] = now
        if any(entry["state"] == "polling" for entry in entries):
            time.sleep(0.2)


def run_wave(args: argparse.Namespace) -> dict[str, Any]:
    queue_py = _script_path("queue.py", getattr(args, "queue_bin", None))
    worktree_py = _script_path("worktree.py", getattr(args, "worktree_bin", None))
    dispatch_bin = args.dispatch_bin or DEFAULT_DISPATCH_BIN
    herdr_bin = args.herdr_bin or DEFAULT_HERDR_BIN
    max_wave = int(args.max or 0)
    if max_wave < 1:
        max_wave = 3

    baseline = resolve_baseline(args.repo)
    state = os.path.abspath(os.path.expanduser(args.state))
    plan = os.path.abspath(os.path.expanduser(args.plan))
    slice_ids = select_slices(
        ids=args.ids, auto=args.auto, max_wave=max_wave, state=state, queue_py=queue_py
    )
    if not slice_ids:
        return {"baseline": baseline, "results": [], "skipped": []}

    results: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    started = time.time()
    deadline = started + args.timeout

    try:
        for idx, slice_id in enumerate(slice_ids):
            role = "default"
            result: dict[str, Any] = {
                "id": slice_id,
                "role": role,
                "pane_id": None,
                "worktree": None,
                "branch": f"hw/{slice_id}",
                "exit_code": None,
                "reason": "",
                "report": None,
            }
            try:
                item = queue_item(state, slice_id, queue_py)
                role = item.get("role") or "default"
                result["role"] = role
                wt_info = create_worktree(
                    repo=args.repo,
                    slice_id=slice_id,
                    baseline=baseline,
                    base_dir=args.base_dir,
                    worktree_py=worktree_py,
                )
                worktree = wt_info["path"]
                branch = wt_info["branch"]
                result["worktree"] = worktree
                result["branch"] = branch
                start_proc = start_item(
                    state=state,
                    repo=args.repo,
                    slice_id=slice_id,
                    worktree=worktree,
                    branch=branch,
                    baseline=baseline,
                    role=role,
                    queue_py=queue_py,
                )
                if start_proc.returncode != 0:
                    raise WaveError(
                        start_proc.stderr.strip() or f"queue.py start exit {start_proc.returncode}",
                        code=start_proc.returncode or 1,
                    )
                prompt = build_prompt(state=state, slice_id=slice_id, plan=plan, queue_py=queue_py)
                fd, done_file = tempfile.mkstemp(prefix=f"hw-done-{slice_id}-", suffix=".done")
                os.close(fd)
                pane_id = spawn_dispatch(
                    dispatch_bin=dispatch_bin,
                    slice_id=slice_id,
                    role=role,
                    done_file=done_file,
                    worktree=worktree,
                    prompt=prompt,
                    worker_index=idx + 1,
                )
                result["pane_id"] = pane_id
                entry = {
                    "result": result,
                    "pane_id": pane_id,
                    "done_file": done_file,
                    "started": started,
                    "state": "polling",
                    "last_seen": "",
                    "last_change": time.time(),
                    "watchdog_next": time.time() + args.watchdog_interval,
                    "exit_code": None,
                    "reason": "running",
                    "report": None,
                }
                entries.append(entry)
            except WaveError as exc:
                result["exit_code"] = exc.code or 1
                result["reason"] = str(exc)
                result["report"] = None
            results.append(result)

        if entries:
            poll_wave(
                entries,
                deadline=deadline,
                watchdog=not args.no_watchdog,
                watchdog_interval=args.watchdog_interval,
                watchdog_stall=args.watchdog_stall,
                herdr_bin=herdr_bin,
                close_on_finish=args.close,
            )
            for entry in entries:
                entry["result"]["exit_code"] = entry["exit_code"]
                entry["result"]["reason"] = entry["reason"]
                entry["result"]["report"] = entry.get("report")
    finally:
        for entry in entries:
            done_file = entry.get("done_file")
            if done_file:
                try:
                    os.unlink(done_file)
                except OSError:
                    pass
                # Never auto-delete worktrees on timeout/failure.

    return {"baseline": baseline, "results": results}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Parallel wave orchestrator for Hybrid Workflow."
    )
    parser.add_argument("--state", required=True, help="Queue state JSON path.")
    parser.add_argument("--repo", required=True, help="Main git repository path.")
    parser.add_argument("--plan", required=True, help="Plan markdown path.")
    parser.add_argument("--ids", default=None, help="Comma-separated slice IDs.")
    parser.add_argument("--auto", action="store_true", help="Select wave via queue.py ready.")
    parser.add_argument("--max", type=int, default=0, help="Maximum parallel slices.")
    parser.add_argument("--base-dir", default=None, help="Worktree base directory.")
    parser.add_argument("--timeout", type=float, default=300, help="Per-wave deadline in seconds.")
    parser.add_argument("--watchdog-interval", type=float, default=15)
    parser.add_argument("--watchdog-stall", type=float, default=90)
    parser.add_argument("--no-watchdog", action="store_true")
    parser.add_argument("--close", action="store_true", help="Close pane on completion.")
    parser.add_argument("--dispatch-bin", default=None, help="Path to herdr-dispatch.")
    parser.add_argument("--herdr-bin", default=None, help="Path to herdr binary.")
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        payload = run_wave(args)
    except WaveError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return exc.code
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    if any(r.get("exit_code") not in (0,) for r in payload.get("results", [])):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
