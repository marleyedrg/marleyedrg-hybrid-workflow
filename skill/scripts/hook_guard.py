#!/usr/bin/env python3
"""Lifecycle hook guard for the hybrid-queue workflow.

Reads a protojson payload from stdin and emits a single strict protojson object
to stdout, always failing open on missing state or unexpected errors.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from typing import Any

REINJECT_STEP_INTERVAL = 12


def is_within(path_real: str, root_real: str) -> bool:
    if not path_real or not root_real:
        return False
    try:
        return os.path.commonpath([path_real, root_real]) == root_real
    except ValueError:
        return False


def read_json_file(path: str) -> dict[str, Any] | None:
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def write_json_atomic(path: str, payload: dict[str, Any]) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".tmp-hq-hook-",
        suffix=".json",
        dir=parent,
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
            fh.flush()
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def remove_file_quietly(path: str) -> None:
    if path and os.path.exists(path):
        try:
            os.unlink(path)
        except OSError:
            pass


def state_paths(payload: dict[str, Any]) -> tuple[str, str]:
    artifact_dir = (payload.get("artifactDirectoryPath") or "").strip()
    if not artifact_dir:
        return "", ""
    scratch_dir = os.path.join(artifact_dir, "scratch")
    return (
        os.path.join(scratch_dir, "hybrid-queue.json"),
        os.path.join(scratch_dir, ".hybrid-queue-hook-state.json"),
    )


def load_queue(queue_path: str) -> dict[str, Any] | None:
    data = read_json_file(queue_path)
    if not data or not isinstance(data.get("items"), list):
        return None
    return data


def compute_fingerprint(open_items: list[dict[str, Any]]) -> str:
    canonical = [
        [
            it.get("id", ""),
            it.get("status", ""),
            it.get("mode", None),
            int(it.get("attempts", 0) or 0),
        ]
        for it in open_items
    ]
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def build_queue_reminder(items: list[dict[str, Any]], queue_path: str) -> str:
    counts: dict[str, int] = {}
    by_status: dict[str, list[str]] = {}
    for item in items:
        st = str(item.get("status") or "")
        counts[st] = counts.get(st, 0) + 1
        by_status.setdefault(st, []).append(str(item.get("id") or "?"))

    order = (
        "executando",
        "validando",
        "na_fila",
        "aguardando_aprovacao",
        "bloqueado",
        "concluido",
    )
    count_summary = ", ".join(f"{st}={counts[st]}" for st in order if counts.get(st, 0) > 0)

    highlights: list[str] = []
    for st, label in (
        ("executando", "Executando"),
        ("validando", "Validando"),
        ("aguardando_aprovacao", "Aguardando aprovação"),
        ("bloqueado", "Bloqueados"),
    ):
        ids = by_status.get(st)
        if ids:
            highlights.append(f"{label}: {', '.join(ids)}")

    lines = [f"[Fila Híbrida Ativa] {count_summary} (estado: {queue_path})"]
    if highlights:
        lines.append(" | ".join(highlights))
    lines.append(
        "Travas: (1) não edite o workspace enquanto item serial estiver executando; "
        "(2) valide diff e rode testes no sandbox antes de avançar; "
        "(3) atualize .trail/ apenas no fechamento final."
    )
    return "\n".join(lines)


def handle_pre_invocation(payload: dict[str, Any]) -> dict[str, Any]:
    invocation_num = payload.get("invocationNum", 0)
    if invocation_num is None:
        invocation_num = 0
    if int(invocation_num) != 0:
        return {}

    queue_path, debounce_path = state_paths(payload)
    queue = load_queue(queue_path)
    if queue is None:
        remove_file_quietly(debounce_path)
        return {}

    items = queue["items"]
    open_items = [it for it in items if it.get("status") != "concluido"]
    if not open_items:
        remove_file_quietly(debounce_path)
        return {}

    conversation_id = str(payload.get("conversationId") or "")
    initial_steps = int(payload.get("initialNumSteps", 0) or 0)
    fingerprint = compute_fingerprint(open_items)

    prev = read_json_file(debounce_path) or {}
    same_conv = prev.get("conversationId") == conversation_id
    same_fp = prev.get("fingerprint") == fingerprint
    last_step = prev.get("lastInjectedStep")

    should_inject = True
    if same_conv and same_fp and isinstance(last_step, int):
        if 0 <= (initial_steps - last_step) < REINJECT_STEP_INTERVAL:
            should_inject = False

    if not should_inject:
        return {}

    write_json_atomic(
        debounce_path,
        {
            "conversationId": conversation_id,
            "fingerprint": fingerprint,
            "lastInjectedStep": initial_steps,
        },
    )
    reminder = build_queue_reminder(items, queue_path)
    return {"injectSteps": [{"systemMessage": {"systemMessage": reminder}}]}


def handle_pre_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    queue_path, _ = state_paths(payload)
    queue = load_queue(queue_path)
    if queue is None:
        return {"decision": "allow"}

    serial_running = [
        it
        for it in queue["items"]
        if it.get("status") == "executando" and it.get("mode") == "serial"
    ]
    if not serial_running:
        return {"decision": "allow"}

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "allow"}

    target = (
        args.get("Path")
        or args.get("TargetFile")
        or args.get("path")
        or args.get("file_path")
        or ""
    )
    if not isinstance(target, str) or not target.strip():
        return {"decision": "allow"}

    raw_target = os.path.expanduser(target.strip())
    cwd = (payload.get("cwd") or "").strip()
    if not os.path.isabs(raw_target) and cwd:
        raw_target = os.path.join(cwd, raw_target)
    target_real = os.path.realpath(raw_target)

    artifact_dir = (payload.get("artifactDirectoryPath") or "").strip()
    if artifact_dir and is_within(target_real, os.path.realpath(artifact_dir)):
        return {"decision": "allow"}

    workspace_paths = payload.get("workspacePaths") or []
    for ws in workspace_paths:
        if isinstance(ws, str) and ws.strip():
            if is_within(target_real, os.path.realpath(ws.strip())):
                running_id = serial_running[0].get("id", "atual")
                return {
                    "decision": "deny",
                    "reason": (
                        f"Fila híbrida em modo serial: o item '{running_id}' está em "
                        "execução no executor. Aguarde concluir e marque como "
                        "'validando' via queue.py antes de editar arquivos no workspace."
                    ),
                }

    return {"decision": "allow"}


def handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    queue_path, _ = state_paths(payload)
    queue = load_queue(queue_path)
    if queue is None:
        return {"decision": "allow"}

    termination_reason = str(payload.get("terminationReason") or "")
    continuation_active = bool(payload.get("continuationActive", False))
    fully_idle = bool(payload.get("fullyIdle", False))

    if termination_reason != "NO_TOOL_CALL" or continuation_active or not fully_idle:
        return {"decision": "allow"}

    pending = [
        it for it in queue["items"] if it.get("status") in ("validando", "executando")
    ]
    if not pending:
        return {"decision": "allow"}

    ids = ", ".join(f"{it.get('id', '?')}({it.get('status', '?')})" for it in pending)
    return {
        "decision": "continue",
        "reason": (
            f"Fila híbrida ainda possui itens pendentes de validação no sandbox ({ids}). "
            "Revise o git diff, rode os testes no sandbox e atualize o status via queue.py "
            "antes de encerrar."
        ),
    }


def dispatch(payload: dict[str, Any]) -> dict[str, Any]:
    event = payload.get("hookEventName")
    if event == "PreInvocation":
        return handle_pre_invocation(payload)
    if event == "PreToolUse":
        return handle_pre_tool_use(payload)
    if event == "Stop":
        return handle_stop(payload)
    return {}


def main() -> int:
    event = ""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        event = str(payload.get("hookEventName") or "")
        result = dispatch(payload)
    except Exception:
        result = {"decision": "allow"} if event in ("PreToolUse", "Stop") else {}

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
