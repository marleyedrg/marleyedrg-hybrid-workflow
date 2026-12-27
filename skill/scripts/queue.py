#!/usr/bin/env python3
"""CLI manager for the hybrid-queue workflow state and deterministic guards."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from typing import Any

try:
    import roles as roles_module
except ImportError:
    roles_module = None

VALID_RISKS = ("low", "medium", "high")
VALID_MODES = ("serial", "worktree", "parallel")
DEFAULT_ROLE = "default"
DEFAULT_MAX_FILES_PER_SLICE = 3
PLAN_PLACEHOLDER_TOKENS = ("-", "—", "–")
PLAN_SLICE_HEADING_RE = re.compile(
    r"^###\s+slice\s+(?P<slice_id>[A-Za-z0-9_.-]+)(?:\s*[—–\-:]\s*(?P<title>.+?))?\s*$",
    re.IGNORECASE,
)
PLAN_ANY_HEADING_RE = re.compile(r"^#{1,3}\s+")
PLAN_FIELD_RE = re.compile(
    r"(?<![A-Za-z])(?:\*\*)?"
    r"(?P<label>acceptance|crit\w+rio de aceite|objective|objetivo|"
    r"risk|risco|files|arquivos|deps|contracts|cases|casos|accept|"
    r"role|parent|branch)"
    r"(?:\*\*)?:(?:\*\*)?",
    re.IGNORECASE,
)
PLAN_LABEL_ALIASES = {
    "risco": "risk",
    "arquivos": "files",
    "cases": "casos",
    "objective": "objetivo",
}
VALID_STATUSES = (
    "queued",
    "awaiting_approval",
    "running",
    "validating",
    "failed",
    "done",
    "blocked",
)
LEGACY_STATUS_MAP = {
    "na_fila": "queued",
    "aguardando_aprovacao": "awaiting_approval",
    "executando": "running",
    "validando": "validating",
    "falhou": "failed",
    "concluido": "done",
    "bloqueado": "blocked",
}
MAX_ATTEMPTS = 2
DEFAULT_MAX_WORKTREES = 3


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_rel_path(raw: str) -> str:
    cleaned = raw.replace("\\", "/").strip()
    if not cleaned:
        return ""
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    norm = posixpath.normpath(cleaned)
    if norm == ".":
        return "."
    return norm.rstrip("/") or "/"


def parse_csv_list(raw: str | None, *, normalize_paths: bool = False) -> list[str]:
    if not raw:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for part in raw.split(","):
        val = normalize_rel_path(part) if normalize_paths else part.strip()
        if val and val not in seen:
            seen.add(val)
            result.append(val)
    return result


def dedupe_keep_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def paths_overlap(a: str, b: str) -> bool:
    if a == b or a == "." or b == ".":
        return True
    return a.startswith(b + "/") or b.startswith(a + "/")


def items_overlap(
    item_a: dict[str, Any],
    item_b: dict[str, Any],
    *,
    allow_same_dir: bool = True,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    file_hits: list[str] = []
    for fa in item_a.get("files", []):
        for fb in item_b.get("files", []):
            if paths_overlap(fa, fb):
                file_hits.append(fa if fa == fb else f"{fa} <-> {fb}")
    if file_hits:
        reasons.append(f"files ({', '.join(dedupe_keep_order(file_hits))})")

    if not allow_same_dir:
        dirs_a = {
            posixpath.dirname(f)
            for f in item_a.get("files", [])
            if posixpath.dirname(f) not in ("", ".", "/")
        }
        dirs_b = {
            posixpath.dirname(f)
            for f in item_b.get("files", [])
            if posixpath.dirname(f) not in ("", ".", "/")
        }
        for shared in sorted(dirs_a & dirs_b):
            reasons.append(f"same directory: {shared}")

    contracts_a = set(item_a.get("contracts", []))
    contracts_b = set(item_b.get("contracts", []))
    shared_contracts = sorted(contracts_a & contracts_b)
    if shared_contracts:
        reasons.append(f"contracts ({', '.join(shared_contracts)})")

    return (len(reasons) > 0), reasons


def shares_directory(files_a: list[str], files_b: list[str]) -> bool:
    dirs_a = {posixpath.dirname(f) for f in files_a if posixpath.dirname(f) not in ("", ".")}
    dirs_b = {posixpath.dirname(f) for f in files_b if posixpath.dirname(f) not in ("", ".")}
    return bool(dirs_a & dirs_b)


def resolve_state_path(args: argparse.Namespace) -> str:
    state_path = getattr(args, "state", None) or os.environ.get("HYBRID_QUEUE_STATE")
    if not state_path:
        fail_cli(
            "Provide --state <ArtifactDirectory>/scratch/hybrid-queue.json "
            "or set HYBRID_QUEUE_STATE."
        )
    return os.path.abspath(os.path.expanduser(state_path))


@contextmanager
def _state_lock(state_path: str, *, exclusive: bool = True):
    lock_path = state_path + ".lock"
    parent_dir = os.path.dirname(state_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield fd
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _read_state_unlocked(state_path: str) -> dict[str, Any]:
    if not os.path.exists(state_path):
        fail_cli(f"Queue file not found: {state_path}. Run 'init' first.")
    try:
        with open(state_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        fail_cli(f"Error reading state '{state_path}': {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        fail_cli(f"Invalid format in '{state_path}'.")
    for item in data["items"]:
        if isinstance(item, dict):
            status = item.get("status")
            if isinstance(status, str) and status in LEGACY_STATUS_MAP:
                item["status"] = LEGACY_STATUS_MAP[status]
    return data


def _write_state_unlocked(state_path: str, data: dict[str, Any]) -> None:
    parent_dir = os.path.dirname(state_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".tmp-hybrid-queue-",
        suffix=".json",
        dir=parent_dir or ".",
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, state_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def load_state(state_path: str) -> dict[str, Any]:
    with _state_lock(state_path, exclusive=False):
        return _read_state_unlocked(state_path)


def save_state(state_path: str, data: dict[str, Any]) -> None:
    with _state_lock(state_path, exclusive=True):
        _write_state_unlocked(state_path, data)


@contextmanager
def locked_state(state_path: str):
    """Hold an exclusive flock over the full read -> modify -> write cycle.

    The state is only persisted when the body exits without an exception.
    """
    with _state_lock(state_path, exclusive=True):
        data = _read_state_unlocked(state_path)
        yield data
        _write_state_unlocked(state_path, data)


def fail_cli(message: str, code: int = 1) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(code)


def find_item(data: dict[str, Any], item_id: str) -> dict[str, Any]:
    for item in data["items"]:
        if item.get("id") == item_id:
            return item
    fail_cli(f"Item '{item_id}' not found in queue.")


def items_by_id(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in data["items"]}


def is_ready_to_start(item: dict[str, Any], lookup: dict[str, dict[str, Any]]) -> bool:
    if item.get("status") != "queued":
        return False
    return all(lookup.get(dep, {}).get("status") == "done" for dep in item.get("deps", []))


def append_note(item: dict[str, Any], text: str) -> None:
    existing = (item.get("notes") or "").strip()
    item["notes"] = f"{existing}\n{text}".strip() if existing else text


def depends_on_transitively(
    item_id: str,
    target_id: str,
    lookup: dict[str, dict[str, Any]],
) -> bool:
    visited: set[str] = set()
    stack = list(lookup.get(item_id, {}).get("deps", []))
    while stack:
        dep = stack.pop()
        if dep == target_id:
            return True
        if dep not in visited:
            visited.add(dep)
            stack.extend(lookup.get(dep, {}).get("deps", []))
    return False


def apply_auto_dependencies(
    candidate: dict[str, Any],
    existing_items: list[dict[str, Any]],
) -> list[str]:
    added_reasons: list[str] = []
    deps = list(candidate.get("deps", []))
    lookup = {it["id"]: it for it in existing_items}
    for other in existing_items:
        if other["id"] == candidate["id"]:
            continue
        if other.get("status") == "done":
            continue
        if depends_on_transitively(other["id"], candidate["id"], lookup):
            continue
        overlaps, reasons = items_overlap(candidate, other)
        if overlaps:
            if other["id"] not in deps:
                deps.append(other["id"])
            added_reasons.append(f"{other['id']} ({'; '.join(reasons)})")
    candidate["deps"] = dedupe_keep_order(deps)
    return added_reasons


def strip_plan_token(raw: str, *, keep_inner_backticks: bool = False) -> str:
    val = raw.strip()
    while val.startswith("|"):
        val = val[1:].strip()
    while val.endswith("|"):
        val = val[:-1].strip()
    if keep_inner_backticks:
        if len(val) >= 2 and val.startswith("`") and val.endswith("`"):
            val = val[1:-1].strip()
        return val
    val = val.replace("`", "").strip()
    while val.startswith("|"):
        val = val[1:].strip()
    while val.endswith("|"):
        val = val[:-1].strip()
    return val


def parse_plan_csv(raw: str, *, normalize_paths: bool = False) -> list[str]:
    cleaned = raw.replace("`", "")
    items = parse_csv_list(cleaned, normalize_paths=normalize_paths)
    return [item for item in items if item not in PLAN_PLACEHOLDER_TOKENS]


def parse_plan_slices(text: str) -> list[dict[str, Any]]:
    slices: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_fence = False
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if stripped.startswith("#"):
            heading = PLAN_SLICE_HEADING_RE.match(line)
            if heading:
                slice_id = heading.group("slice_id").strip()
                title = (heading.group("title") or slice_id).strip()
                current = {"id": slice_id, "title": title, "lines": []}
                slices.append(current)
                continue
            if PLAN_ANY_HEADING_RE.match(line):
                current = None
                continue
        if current is not None:
            current["lines"].append(line)
    return slices


def normalize_plan_label(label: str) -> str:
    normalized = label.strip().lower()
    if re.fullmatch(r"crit\w+rio de aceite", normalized):
        return "accept"
    return PLAN_LABEL_ALIASES.get(normalized, normalized)


def parse_casos_value(raw: str) -> list[str]:
    value = strip_plan_token(raw)
    if not value or value in PLAN_PLACEHOLDER_TOKENS:
        return []
    parts = value.split(";") if ";" in value else [value]
    return [
        item.strip()
        for item in parts
        if item.strip() and item.strip() not in PLAN_PLACEHOLDER_TOKENS
    ]


def plan_field_matches(body: str) -> list[re.Match[str]]:
    matches: list[re.Match[str]] = []
    for match in PLAN_FIELD_RE.finditer(body):
        prefix = body[: match.start()].rstrip()
        if not prefix or prefix.endswith("|"):
            matches.append(match)
    return matches


def parse_slice_fields(lines: list[str]) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "risk": "",
        "files": "",
        "deps": "",
        "contracts": "",
        "objetivo": "",
        "casos": [],
        "acceptance": [],
        "role": "",
        "parent": "",
        "branch": "",
    }
    in_casos_block = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        is_bullet = stripped.startswith("- ") or stripped.startswith("* ")
        body = stripped[2:].strip() if is_bullet else stripped
        matches = plan_field_matches(body)
        if not matches:
            if in_casos_block and is_bullet:
                value = strip_plan_token(body, keep_inner_backticks=True)
                if value and value not in PLAN_PLACEHOLDER_TOKENS:
                    fields["casos"].append(value)
            else:
                in_casos_block = False
            continue
        for index, match in enumerate(matches):
            label = normalize_plan_label(match.group("label"))
            start = match.end()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
            raw_value = body[start:end]
            if label in ("accept", "acceptance"):
                value = strip_plan_token(raw_value, keep_inner_backticks=True)
                if value and value not in PLAN_PLACEHOLDER_TOKENS:
                    fields["acceptance"].append(value)
            elif label == "casos":
                fields["casos"].extend(parse_casos_value(raw_value))
            elif label in fields and label != "acceptance":
                fields[label] = strip_plan_token(raw_value)
        in_casos_block = any(
            normalize_plan_label(match.group("label")) == "casos" for match in matches
        )
    return fields


def _valid_roles() -> set[str] | None:
    if roles_module is not None:
        try:
            return {role["role"] for role in roles_module.list_roles()}
        except Exception:
            return None
    return None


def build_items_from_plan(
    text: str,
    *,
    max_files_per_slice: int,
    allow_wide_slice: bool,
) -> tuple[list[dict[str, Any]], list[str]]:
    raw_slices = parse_plan_slices(text)
    if not raw_slices:
        fail_cli("No '### Slice <id>' section found in plan.")

    seen_ids: set[str] = set()
    for raw_slice in raw_slices:
        slice_id = raw_slice["id"]
        if slice_id in seen_ids:
            fail_cli(f"Duplicate slice in plan: '{slice_id}'.")
        seen_ids.add(slice_id)

    items: list[dict[str, Any]] = []
    for raw_slice in raw_slices:
        slice_id = raw_slice["id"]
        fields = parse_slice_fields(raw_slice["lines"])

        risk = fields["risk"].strip().lower() or "low"
        if risk not in VALID_RISKS:
            fail_cli(
                f"Slice '{slice_id}': invalid risk '{fields['risk']}' "
                f"(use: {', '.join(VALID_RISKS)})."
            )

        files = parse_plan_csv(fields["files"], normalize_paths=True)
        if not files:
            fail_cli(f"Slice '{slice_id}': **Files:** field missing or empty.")
        if len(files) > max_files_per_slice and not allow_wide_slice:
            fail_cli(
                f"Slice '{slice_id}' exceeds the limit of {max_files_per_slice} files "
                f"({len(files)}): {', '.join(files)}. Use --allow-wide-slice for an explicit exception."
            )

        acceptance = fields["acceptance"]
        if not acceptance:
            fail_cli(f"Slice '{slice_id}': **Accept:** field missing or empty.")

        deps = parse_plan_csv(fields["deps"])
        for dep in deps:
            if dep == slice_id:
                fail_cli(f"Slice '{slice_id}' cannot depend on itself.")
            if dep not in seen_ids:
                fail_cli(f"Slice '{slice_id}': dependency '{dep}' does not exist in plan.")

        role = fields["role"].strip() or DEFAULT_ROLE
        valid_roles = _valid_roles()
        if valid_roles is not None and role not in valid_roles:
            fail_cli(
                f"Slice '{slice_id}': invalid role '{role}' "
                f"(use: {', '.join(sorted(valid_roles))})."
            )
        parent = fields["parent"].strip() or None
        if parent in PLAN_PLACEHOLDER_TOKENS:
            parent = None

        initial_status = "awaiting_approval" if risk == "high" else "queued"
        items.append(
            {
                "id": slice_id,
                "title": raw_slice["title"],
                "objetivo": fields["objetivo"].strip(),
                "files": files,
                "contracts": parse_plan_csv(fields["contracts"]),
                "casos": fields["casos"],
                "deps": deps,
                "acceptance": acceptance,
                "risk": risk,
                "role": role,
                "parent": parent,
                "status": initial_status,
                "mode": None,
                "attempts": 0,
                "worktree": None,
                "branch": None,
                "pane_id": None,
                "notes": "",
                "updated_at": now_iso(),
            }
        )

    overlap_warnings: list[str] = []
    processed: list[dict[str, Any]] = []
    for item in items:
        overlap_warnings.extend(apply_auto_dependencies(item, processed))
        processed.append(item)
    return items, overlap_warnings


def cmd_init(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    if args.max_worktrees < 1:
        fail_cli("--max-worktrees must be >= 1.")
    if args.max_files_per_slice < 1:
        fail_cli("--max-files-per-slice must be >= 1.")
    if os.path.exists(state_path) and not args.force:
        fail_cli(f"Queue already exists at {state_path}. Use --force to recreate.")

    items: list[dict[str, Any]] = []
    overlap_warnings: list[str] = []
    if args.from_plan:
        plan_path = os.path.abspath(os.path.expanduser(args.from_plan))
        try:
            with open(plan_path, "r", encoding="utf-8") as fh:
                plan_text = fh.read()
        except OSError as exc:
            fail_cli(f"Error reading plan '{plan_path}': {exc}")
        items, overlap_warnings = build_items_from_plan(
            plan_text,
            max_files_per_slice=args.max_files_per_slice,
            allow_wide_slice=args.allow_wide_slice,
        )

    state = {
        "version": 1,
        "max_parallel_worktrees": args.max_worktrees,
        "slices_since_compact": 0,
        "created_at": now_iso(),
        "items": items,
    }
    save_state(state_path, state)
    print(f"Queue initialized at {state_path} (max_parallel_worktrees={args.max_worktrees}).")
    if args.from_plan:
        summary = ", ".join(f"{item['id']}({item['status']})" for item in items)
        print(f"Items loaded from plan ({len(items)}): {summary}")
        if overlap_warnings:
            print(
                "WARNING [auto-dependency]: overlap detected; dependencies added -> "
                + ", ".join(overlap_warnings)
            )


def cmd_add(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    with locked_state(state_path) as data:
        lookup = items_by_id(data)

        item_id = args.id.strip()
        if not item_id:
            fail_cli("--id cannot be empty.")
        if item_id in lookup:
            fail_cli(f"An item with id '{item_id}' already exists.")

        files = parse_csv_list(args.files, normalize_paths=True)
        if not files:
            fail_cli("--files must contain at least one target file or path.")

        contracts = parse_csv_list(args.contracts)
        deps = parse_csv_list(args.deps)
        for dep in deps:
            if dep not in lookup:
                fail_cli(f"Dependency '{dep}' does not exist in queue.")

        acceptance = [cmd.strip() for cmd in args.acceptance if cmd.strip()]
        if not acceptance:
            fail_cli("--acceptance must contain at least one executable command.")

        initial_status = "awaiting_approval" if args.risk == "high" else "queued"
        role = (getattr(args, "role", None) or DEFAULT_ROLE).strip() or DEFAULT_ROLE
        valid_roles = _valid_roles()
        if valid_roles is not None and role not in valid_roles:
            fail_cli(
                f"Invalid role '{role}' (use: {', '.join(sorted(valid_roles))})."
            )
        new_item: dict[str, Any] = {
            "id": item_id,
            "title": args.title.strip(),
            "files": files,
            "contracts": contracts,
            "casos": [],
            "deps": deps,
            "acceptance": acceptance,
            "risk": args.risk,
            "role": role,
            "parent": None,
            "status": initial_status,
            "mode": None,
            "attempts": 0,
            "worktree": None,
            "branch": None,
            "pane_id": None,
            "notes": "",
            "updated_at": now_iso(),
        }

        overlap_warnings = apply_auto_dependencies(new_item, data["items"])
        data["items"].append(new_item)

    print(f"Item '{item_id}' added with status '{initial_status}' (risk={args.risk}).")
    if overlap_warnings:
        print(
            "WARNING [auto-dependency]: overlap detected; dependencies added -> "
            + ", ".join(overlap_warnings)
        )


def cmd_approve(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    with locked_state(state_path) as data:
        item = find_item(data, args.id)
        if item["status"] != "awaiting_approval":
            fail_cli(
                f"Item '{item['id']}' is in '{item['status']}'; "
                "only items in 'awaiting_approval' can be approved."
            )
        item["status"] = "queued"
        item["updated_at"] = now_iso()
    print(f"Item '{item['id']}' approved -> 'queued'.")


def cmd_start(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    with locked_state(state_path) as data:
        lookup = items_by_id(data)
        item = find_item(data, args.id)
        retry = bool(getattr(args, "retry", False))
        current_attempts = int(item.get("attempts", 0) or 0)
        has_prior = bool(item.get("baseline")) or current_attempts > 0

        if retry:
            if item["status"] == "done":
                fail_cli(f"Cannot restart '{item['id']}': current status is 'done'.")
            if item["status"] not in ("queued", "running", "validating", "failed") and not has_prior:
                fail_cli(
                    f"Cannot restart '{item['id']}': current status is '{item['status']}'."
                )
        elif item["status"] != "queued":
            fail_cli(
                f"Cannot start '{item['id']}': current status is '{item['status']}' "
                "(requires 'queued')."
            )

        if not retry or item["status"] == "queued":
            pending_deps = [
                f"{dep}({lookup.get(dep, {}).get('status', 'missing')})"
                for dep in item.get("deps", [])
                if lookup.get(dep, {}).get("status") != "done"
            ]
            if pending_deps:
                fail_cli(
                    f"Item '{item['id']}' is waiting on unfinished dependencies: {', '.join(pending_deps)}."
                )

        all_active = [
            it for it in data["items"] if it.get("status") in ("running", "validating")
        ]
        active = [it for it in all_active if it["id"] != item["id"]]
        running = [it for it in active if it.get("status") == "running"]
        mode = args.mode
        if mode == "serial":
            running_serial = [it["id"] for it in running if it.get("mode") == "serial"]
            if running_serial:
                fail_cli(
                    f"Serial mode busy with: {', '.join(running_serial)}. "
                    "Finish or move to 'validating' before starting another serial item."
                )
        else:
            max_wt = int(data.get("max_parallel_worktrees", DEFAULT_MAX_WORKTREES))
            running_wt = [it for it in running if it.get("mode") in ("worktree", "parallel")]
            if len(running_wt) >= max_wt:
                fail_cli(
                    f"Parallel worktree limit reached ({len(running_wt)}/{max_wt}): "
                    f"{', '.join(it['id'] for it in running_wt)}."
                )

        for other in active:
            overlaps, reasons = items_overlap(item, other)
            if overlaps:
                fail_cli(
                    f"Conflict with {other.get('status', 'running')} item '{other['id']}': "
                    f"{'; '.join(reasons)}."
                )

        baseline_raw = getattr(args, "baseline", None)
        if baseline_raw is not None:
            baseline_raw = baseline_raw.strip()
            if not baseline_raw:
                fail_cli("--baseline cannot be empty.", code=2)
            repo = (getattr(args, "repo", None) or ".").strip() or "."
            worktree_arg = args.worktree.strip() if args.worktree else None
            check_repo = repo
            if mode in ("worktree", "parallel") and worktree_arg:
                check_repo = worktree_arg
            if not retry:
                status_proc = subprocess.run(
                    ["git", "-C", check_repo, "status", "--porcelain"],
                    capture_output=True,
                    text=True,
                )
                if status_proc.returncode != 0:
                    fail_cli(
                        f"Error checking git in '{check_repo}': {status_proc.stderr.strip()}",
                        code=2,
                    )
                if status_proc.stdout.strip():
                    fail_cli("dirty working tree: commit or stash before starting", code=2)
            rev_proc = subprocess.run(
                ["git", "-C", repo, "rev-parse", "--verify", f"{baseline_raw}^{{commit}}"],
                capture_output=True,
                text=True,
            )
            if rev_proc.returncode != 0:
                fail_cli(f"invalid baseline: '{baseline_raw}'.", code=2)
            item["baseline"] = rev_proc.stdout.strip()

        if retry:
            if item.get("baseline"):
                print(
                    f"rollback: git reset --hard {item['baseline']} "
                    "&& git clean -fd (working branch only)"
                )
            next_attempt = current_attempts + 1
            if next_attempt > MAX_ATTEMPTS:
                fail_cli(
                    f"max {MAX_ATTEMPTS} attempts reached: replan slice (revision tNr2) "
                    "or return to user",
                    code=2,
                )
            item["attempts"] = next_attempt
        elif baseline_raw is not None and current_attempts == 0:
            item["attempts"] = 1

        item["status"] = "running"
        item["mode"] = mode
        item["worktree"] = args.worktree.strip() if args.worktree else None
        role_arg = getattr(args, "role", None)
        if role_arg is not None and role_arg.strip():
            role = role_arg.strip()
            valid_roles = _valid_roles()
            if valid_roles is not None and role not in valid_roles:
                fail_cli(
                    f"Invalid role '{role}' (use: {', '.join(sorted(valid_roles))})."
                )
            item["role"] = role
        elif not item.get("role"):
            item["role"] = DEFAULT_ROLE
        branch_arg = getattr(args, "branch", None)
        if branch_arg is not None and branch_arg.strip():
            item["branch"] = branch_arg.strip()
        pane_arg = getattr(args, "pane_id", None)
        if pane_arg is not None and pane_arg.strip():
            item["pane_id"] = pane_arg.strip()
        item["updated_at"] = now_iso()
    wt_info = f", worktree={item['worktree']}" if item["worktree"] else ""
    print(f"Item '{item['id']}' started -> 'running' (mode={mode}{wt_info}).")


def cmd_validating(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    with locked_state(state_path) as data:
        item = find_item(data, args.id)
        if item["status"] != "running":
            fail_cli(
                f"Item '{item['id']}' is in '{item['status']}'; "
                "only 'running' items can move to 'validating'."
            )
        item["status"] = "validating"
        item["updated_at"] = now_iso()
    print(
        f"Item '{item['id']}' -> 'validating'. "
        "Review the git diff and run the acceptance criteria in the sandbox: "
        + " | ".join(item.get("acceptance", []))
    )
    if item.get("risk") in ("medium", "high"):
        print(
            "Adversarial gate required: review plan x git diff with file:line evidence "
            "and verdict GO (done), RESHAPE (fail), or KILL (replan)."
        )


def cmd_done(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    with locked_state(state_path) as data:
        item = find_item(data, args.id)
        if item["status"] != "validating" and not args.force:
            fail_cli(
                f"Item '{item['id']}' is in '{item['status']}'; "
                "move to 'validating' and run the tests in the sandbox before finishing "
                "(or use --force)."
            )
        if item["status"] == "done":
            print(f"Item '{item['id']}' was already 'done'.")
            return
        if item.get("baseline") and not item.get("recorded"):
            fail_cli(
                f"Item '{item['id']}' has a baseline and requires 'record' (with contracts/deviations) "
                "or 'record --none' before 'done'.",
                code=2,
            )

        item["status"] = "done"
        commit = getattr(args, "commit", None)
        if commit is not None:
            item["commit"] = commit.strip() or None
        item["updated_at"] = now_iso()
        data["slices_since_compact"] = int(data.get("slices_since_compact", 0)) + 1

    lookup = items_by_id(data)
    unblocked = [
        other["id"]
        for other in data["items"]
        if item["id"] in other.get("deps", []) and is_ready_to_start(other, lookup)
    ]

    stale_candidates: list[str] = []
    for other in data["items"]:
        if other["id"] == item["id"]:
            continue
        if other.get("status") in ("done", "blocked"):
            continue
        related = (
            item["id"] in other.get("deps", [])
            or bool(set(item.get("contracts", [])) & set(other.get("contracts", [])))
            or shares_directory(item.get("files", []), other.get("files", []))
            or items_overlap(item, other)[0]
        )
        if related:
            stale_candidates.append(f"{other['id']} ({other['status']})")

    print(f"Item '{item['id']}' -> 'done'.")
    if unblocked:
        print("Unblocked and ready for 'start': " + ", ".join(unblocked))
    if stale_candidates:
        print(
            "WARNING [context revalidation]: check the git diff before dispatching related items "
            "-> " + ", ".join(stale_candidates)
        )


def cmd_fail(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    with locked_state(state_path) as data:
        item = find_item(data, args.id)
        if item["status"] not in ("running", "validating"):
            fail_cli(
                f"Item '{item['id']}' is in '{item['status']}'; "
                "failure can only be recorded in 'running' or 'validating'."
            )

        reason = args.reason.strip()
        if not reason:
            fail_cli("--reason cannot be empty.")

        current_attempts = int(item.get("attempts", 0) or 0)
        if item.get("baseline"):
            item["attempts"] = max(current_attempts, 1)
        else:
            item["attempts"] = current_attempts + 1
        item["mode"] = None
        item["worktree"] = None
        item["updated_at"] = now_iso()
        append_note(item, f"[attempt {item['attempts']}] {reason}")

        if item.get("baseline"):
            print(
                f"rollback: git reset --hard {item['baseline']} "
                "(working branch only)"
            )

        if item["attempts"] < MAX_ATTEMPTS:
            item["status"] = "queued"
            remaining = MAX_ATTEMPTS - item["attempts"]
            print(
                f"Failure recorded on '{item['id']}' ({item['attempts']}/{MAX_ATTEMPTS}); "
                f"returned to 'queued' ({remaining} attempts remaining)."
            )
            return

        item["status"] = "blocked"
        newly_blocked: list[str] = []
        frontier = [item["id"]]
        seen = {item["id"]}
        while frontier:
            current = frontier.pop(0)
            for other in data["items"]:
                if other["id"] in seen:
                    continue
                if other.get("status") == "done":
                    continue
                if current in other.get("deps", []):
                    seen.add(other["id"])
                    frontier.append(other["id"])
                    if other.get("status") != "blocked":
                        other["status"] = "blocked"
                        other["mode"] = None
                        other["worktree"] = None
                        other["updated_at"] = now_iso()
                        append_note(other, f"blocked by failure in {current}")
                        newly_blocked.append(other["id"])

    print(f"Item '{item['id']}' reached {MAX_ATTEMPTS} failures -> 'blocked' (needs 'replan').")
    if newly_blocked:
        print("Dependents blocked in cascade: " + ", ".join(newly_blocked))


def cmd_replan(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    with locked_state(state_path) as data:
        lookup = items_by_id(data)
        item = find_item(data, args.id)

        if item["status"] == "done":
            fail_cli(f"Item '{item['id']}' is already 'done'.")

        if args.title is not None:
            title = args.title.strip()
            if not title:
                fail_cli("--title cannot be empty.")
            item["title"] = title
        if args.files is not None:
            files = parse_csv_list(args.files, normalize_paths=True)
            if not files:
                fail_cli("--files must contain at least one valid path.")
            item["files"] = files
        if args.contracts is not None:
            item["contracts"] = parse_csv_list(args.contracts)
        if args.deps is not None:
            deps = parse_csv_list(args.deps)
            for dep in deps:
                if dep == item["id"]:
                    fail_cli("Item cannot depend on itself.")
                if dep not in lookup:
                    fail_cli(f"Dependency '{dep}' does not exist in queue.")
                if depends_on_transitively(dep, item["id"], lookup):
                    fail_cli(f"Dependency '{dep}' would create a cycle with '{item['id']}'.")
            item["deps"] = deps
        if args.acceptance:
            acceptance = [cmd.strip() for cmd in args.acceptance if cmd.strip()]
            if not acceptance:
                fail_cli("--acceptance cannot contain only empty strings.")
            item["acceptance"] = acceptance
        if args.risk is not None:
            item["risk"] = args.risk

        item["attempts"] = 0
        item["mode"] = None
        item["worktree"] = None
        item["status"] = "awaiting_approval" if item["risk"] == "high" else "queued"
        item["updated_at"] = now_iso()
        append_note(item, f"[replan] reset to '{item['status']}'")

        overlap_warnings = apply_auto_dependencies(item, data["items"])

        unblocked_dependents: list[str] = []
        changed = True
        while changed:
            changed = False
            lookup = items_by_id(data)
            for other in data["items"]:
                if other["id"] == item["id"]:
                    continue
                if other.get("status") != "blocked":
                    continue
                if int(other.get("attempts", 0)) >= MAX_ATTEMPTS:
                    continue
                if item["id"] not in other.get("deps", []) and not any(
                    dep in unblocked_dependents for dep in other.get("deps", [])
                ):
                    continue
                if any(lookup.get(dep, {}).get("status") == "blocked" for dep in other.get("deps", [])):
                    continue
                other["status"] = (
                    "awaiting_approval" if other.get("risk") == "high" else "queued"
                )
                other["updated_at"] = now_iso()
                append_note(other, f"[replan] unblocked after replan of {item['id']}")
                unblocked_dependents.append(other["id"])
                changed = True

    print(f"Item '{item['id']}' replanned -> '{item['status']}' (attempts=0).")
    if overlap_warnings:
        print(
            "WARNING [auto-dependency]: overlap detected -> "
            + ", ".join(overlap_warnings)
        )
    if unblocked_dependents:
        print("Unblocked dependents: " + ", ".join(unblocked_dependents))


def cmd_record(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    with locked_state(state_path) as data:
        item = find_item(data, args.id)
        if item["status"] not in ("running", "validating"):
            fail_cli(
                f"Item '{item['id']}' is in '{item['status']}'; "
                "record can only be registered in 'running' or 'validating'."
            )

        contracts = [c.strip() for c in (args.contract or []) if c.strip()]
        deviations = [d.strip() for d in (args.deviation or []) if d.strip()]
        if not args.none and not contracts and not deviations:
            fail_cli("Provide --contract, --deviation, or --none.")

        item["actual_contracts"] = contracts
        item["deviations"] = deviations
        item["recorded"] = True
        item["updated_at"] = now_iso()
    print(
        f"Record registered on '{item['id']}': contracts={len(contracts)}, "
        f"deviations={len(deviations)}."
    )


def cmd_compacted(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    with locked_state(state_path) as data:
        data["slices_since_compact"] = 0
        data["compacted_at"] = now_iso()
    print("Compaction registered: slices_since_compact=0.")


def compute_next_action(data: dict[str, Any]) -> str:
    lookup = items_by_id(data)
    for item in data["items"]:
        if item.get("status") == "running":
            return f"continue '{item['id']}' (running)"
    for item in data["items"]:
        if item.get("status") == "validating":
            return f"validate '{item['id']}'"
    for item in data["items"]:
        if is_ready_to_start(item, lookup):
            return f"start '{item['id']}'"
    for item in data["items"]:
        if item.get("status") == "awaiting_approval":
            return f"approve '{item['id']}'"
    for item in data["items"]:
        if item.get("status") == "blocked":
            return f"replan '{item['id']}'"
    return "no pending action"


def cmd_status(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return

    counts = {status: 0 for status in VALID_STATUSES}
    for item in data["items"]:
        st = item.get("status", "")
        counts[st] = counts.get(st, 0) + 1

    summary = ", ".join(f"{st}={counts[st]}" for st in VALID_STATUSES if counts.get(st, 0) > 0)
    slices_since_compact = int(data.get("slices_since_compact", 0))
    print(
        f"Hybrid queue ({len(data['items'])} items | "
        f"max_worktrees={data.get('max_parallel_worktrees', DEFAULT_MAX_WORKTREES)} | "
        f"slices_since_compact={slices_since_compact}): {summary or 'empty'}"
    )
    print("id | status | attempts | baseline | actual_contracts | deviations")
    for item in data["items"]:
        baseline = item.get("baseline") or ""
        short_baseline = baseline[:8] if baseline else "-"
        actual_contracts = len(item.get("actual_contracts") or [])
        deviations = len(item.get("deviations") or [])
        print(
            f"{item['id']} | {item['status']} | "
            f"{item.get('attempts', 0)}/{MAX_ATTEMPTS} | {short_baseline} | "
            f"{actual_contracts} | {deviations}"
        )
    print(f"next_action: {compute_next_action(data)}")
    print(f"slices_since_compact: {slices_since_compact}")


def cmd_ready(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    lookup = items_by_id(data)

    max_wave = int(getattr(args, "max", None) or 0)
    if max_wave < 1:
        max_wave = int(data.get("max_parallel_worktrees", DEFAULT_MAX_WORKTREES))

    active = [
        it for it in data["items"] if it.get("status") in ("running", "validating")
    ]

    wave: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    for item in data["items"]:
        item_id = item.get("id")
        if item.get("status") == "awaiting_approval":
            skipped.append({"id": item_id, "reason": "awaiting_approval"})
            continue
        if item.get("status") != "queued":
            continue

        pending_deps = [
            dep
            for dep in item.get("deps", [])
            if lookup.get(dep, {}).get("status") != "done"
        ]
        if pending_deps:
            skipped.append(
                {
                    "id": item_id,
                    "reason": "unfinished dependencies: " + ", ".join(pending_deps),
                }
            )
            continue

        if len(wave) >= max_wave:
            skipped.append({"id": item_id, "reason": "wave limit reached"})
            continue

        allow_same_dir = bool(getattr(args, "allow_same_dir", False))
        conflict: list[str] = []
        for other in active:
            overlaps, reasons = items_overlap(
                item, other, allow_same_dir=allow_same_dir
            )
            if overlaps:
                conflict.append(f"{other['id']} ({'; '.join(reasons)})")
        if conflict:
            skipped.append(
                {
                    "id": item_id,
                    "reason": "conflicts with active: " + ", ".join(conflict),
                }
            )
            continue

        wave_conflict: list[str] = []
        for other in wave:
            overlaps, reasons = items_overlap(
                item, other, allow_same_dir=allow_same_dir
            )
            if overlaps:
                wave_conflict.append(f"{other['id']} ({'; '.join(reasons)})")
        if wave_conflict:
            skipped.append(
                {
                    "id": item_id,
                    "reason": "conflicts with wave: " + ", ".join(wave_conflict),
                }
            )
            continue

        wave.append(item)

    if args.json:
        print(json.dumps({"wave": wave, "skipped": skipped}, indent=2, ensure_ascii=False))
        return

    if wave:
        print("ready wave: " + ", ".join(it["id"] for it in wave))
    else:
        print("ready wave: (empty)")
    for entry in skipped:
        print(f"skipped {entry['id']}: {entry['reason']}")


def cmd_prompt(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    lookup = items_by_id(data)
    item = find_item(data, args.id)

    lines = [
        "Scope rules:",
        "- You may read other files; you may only edit files in "
        "Allowed files.",
        "- Do not modify tests outside Allowed files.",
        "- Write tests for each item in Cases: (when present).",
        "- In existing test files, only add lines "
        "(never remove/change assertions).",
        "- Do not add skip/xfail to tests.",
        "- Run the acceptance criteria (Accept) before finishing.",
        "Finish with a REPORT in <= 10 lines (STATUS, FILES, DEVIATIONS, TESTS, "
        "TESTS_ADDED, NOTES).",
    ]
    objetivo = (item.get("objetivo") or "").strip() or item["title"]
    lines += [
        f"ID: {item['id']}",
        f"Objective: {objetivo}",
        f"Risk: {item['risk']}",
        "Allowed files: " + ", ".join(item.get("files", [])),
    ]
    role = item.get("role")
    if role and role != DEFAULT_ROLE:
        lines.append(f"Role: {role}")
    worktree = item.get("worktree")
    if worktree:
        branch = item.get("branch")
        if branch:
            lines.append(f"Worktree: {worktree} (branch: {branch})")
        else:
            lines.append(f"Worktree: {worktree}")
    contracts = item.get("contracts", [])
    if contracts:
        lines.append("Contracts: " + ", ".join(contracts))
    casos = item.get("casos") or []
    if casos:
        lines.append("Cases:")
        for caso in casos:
            lines.append(f"- {caso}")
    for dep_id in item.get("deps", []):
        dep = lookup.get(dep_id)
        if dep and dep.get("actual_contracts"):
            lines.append(
                f"Actual contracts from {dep_id}: " + "; ".join(dep["actual_contracts"])
            )
    if args.plan:
        lines.append(f"Plan: {args.plan}")
    if args.constraint:
        lines.append(f"Constraint: {args.constraint}")
    lines.append("Acceptance criteria (Accept):")
    for cmd in item.get("acceptance", []):
        lines.append(f"- {cmd}")
    if args.report:
        lines.append(
            f"At the end, write the report to {args.report} with the exact structured JSON: "
            '{"status":"success|failed","files_changed":[],"changes":[],'
            '"tests":{"passed":0,"failed":0},"pending":[]}'
        )
    print("\n".join(lines))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--state",
        default=argparse.SUPPRESS,
        help="Path to the state JSON (or HYBRID_QUEUE_STATE env var).",
    )

    parser = argparse.ArgumentParser(
        description="Manager for hybrid queue state and guards.",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", parents=[common], help="Initialize the queue.")
    p_init.add_argument("--max-worktrees", type=int, default=DEFAULT_MAX_WORKTREES)
    p_init.add_argument("--from-plan", default=None, help="Create the queue from a Markdown plan.")
    p_init.add_argument(
        "--max-files-per-slice",
        type=int,
        default=DEFAULT_MAX_FILES_PER_SLICE,
        help="Maximum files per slice when using --from-plan.",
    )
    p_init.add_argument(
        "--allow-wide-slice",
        action="store_true",
        help="Allow slices with more files than --max-files-per-slice.",
    )
    p_init.add_argument("--force", action="store_true")
    p_init.set_defaults(func=cmd_init)

    p_add = sub.add_parser("add", parents=[common], help="Add an item to the queue.")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--files", required=True, help="Comma-separated files/paths.")
    p_add.add_argument(
        "--acceptance",
        action="append",
        required=True,
        help="Executable acceptance command (may be repeated).",
    )
    p_add.add_argument("--contracts", default="")
    p_add.add_argument("--deps", default="")
    p_add.add_argument("--risk", choices=VALID_RISKS, default="low")
    p_add.add_argument("--role", default=DEFAULT_ROLE)
    p_add.set_defaults(func=cmd_add)

    p_approve = sub.add_parser(
        "approve", parents=[common], help="Approve a high-risk item for execution."
    )
    p_approve.add_argument("--id", required=True)
    p_approve.set_defaults(func=cmd_approve)

    p_start = sub.add_parser("start", parents=[common], help="Start execution of an item.")
    p_start.add_argument("--id", required=True)
    p_start.add_argument("--mode", choices=VALID_MODES, default="serial")
    p_start.add_argument("--worktree", default=None)
    p_start.add_argument("--branch", default=None)
    p_start.add_argument("--pane-id", default=None)
    p_start.add_argument("--role", default=None)
    p_start.add_argument("--baseline", default=None, help="Baseline SHA (requires a clean tree).")
    p_start.add_argument("--repo", default=".", help="Git repository used to validate the baseline.")
    p_start.add_argument(
        "--retry",
        action="store_true",
        help="Retry an already started/failed slice without requiring a clean tree.",
    )
    p_start.set_defaults(func=cmd_start)

    p_val = sub.add_parser(
        "validating", parents=[common], help="Move item to review and sandbox validation."
    )
    p_val.add_argument("--id", required=True)
    p_val.set_defaults(func=cmd_validating)

    p_done = sub.add_parser("done", parents=[common], help="Finish a validated item.")
    p_done.add_argument("--id", required=True)
    p_done.add_argument("--force", action="store_true")
    p_done.add_argument("--commit", default=None, help="Completion commit SHA.")
    p_done.set_defaults(func=cmd_done)

    p_record = sub.add_parser(
        "record", parents=[common], help="Record actual contracts and deviations for the slice."
    )
    p_record.add_argument("--id", required=True)
    p_record.add_argument("--contract", action="append", default=None)
    p_record.add_argument("--deviation", action="append", default=None)
    p_record.add_argument("--none", action="store_true")
    p_record.set_defaults(func=cmd_record)

    p_compacted = sub.add_parser(
        "compacted", parents=[common], help="Reset slices_since_compact after compaction."
    )
    p_compacted.set_defaults(func=cmd_compacted)

    p_fail = sub.add_parser("fail", parents=[common], help="Record an attempt failure.")
    p_fail.add_argument("--id", required=True)
    p_fail.add_argument("--reason", required=True)
    p_fail.set_defaults(func=cmd_fail)

    p_replan = sub.add_parser(
        "replan", parents=[common], help="Replan a blocked or pending item and reset attempts."
    )
    p_replan.add_argument("--id", required=True)
    p_replan.add_argument("--title", default=None)
    p_replan.add_argument("--files", default=None)
    p_replan.add_argument("--contracts", default=None)
    p_replan.add_argument("--deps", default=None)
    p_replan.add_argument("--acceptance", action="append", default=None)
    p_replan.add_argument("--risk", choices=VALID_RISKS, default=None)
    p_replan.set_defaults(func=cmd_replan)

    p_prompt = sub.add_parser(
        "prompt", parents=[common], help="Print a compact prompt (context pruning) for an item."
    )
    p_prompt.add_argument("--id", required=True)
    p_prompt.add_argument("--plan", default=None)
    p_prompt.add_argument("--constraint", default=None)
    p_prompt.add_argument("--report", default=None)
    p_prompt.set_defaults(func=cmd_prompt)

    p_show = sub.add_parser(
        "show",
        parents=[common],
        help="Show the slice block and execution prompt (--prompt).",
    )
    p_show.add_argument("--id", required=True)
    p_show.add_argument(
        "--prompt",
        action="store_true",
        help="Include the execution prompt with scope and test rules.",
    )
    p_show.add_argument("--plan", default=None)
    p_show.add_argument("--constraint", default=None)
    p_show.add_argument("--report", default=None)
    p_show.set_defaults(func=cmd_prompt)

    p_status = sub.add_parser("status", parents=[common], help="Show queue status.")
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=cmd_status)

    p_ready = sub.add_parser(
        "ready",
        parents=[common],
        help="Select a conflict-free wave of ready items for parallel dispatch.",
    )
    p_ready.add_argument("--max", type=int, default=None)
    p_ready.add_argument("--allow-same-dir", action="store_true")
    p_ready.add_argument("--json", action="store_true")
    p_ready.set_defaults(func=cmd_ready)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
