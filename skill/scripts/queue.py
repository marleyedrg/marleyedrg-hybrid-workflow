#!/usr/bin/env python3
"""CLI manager for the hybrid-queue workflow state and deterministic guards."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import posixpath
import sys
import tempfile
from typing import Any

VALID_RISKS = ("low", "medium", "high")
VALID_MODES = ("serial", "worktree")
VALID_STATUSES = (
    "na_fila",
    "aguardando_aprovacao",
    "executando",
    "validando",
    "concluido",
    "bloqueado",
)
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


def items_overlap(item_a: dict[str, Any], item_b: dict[str, Any]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    file_hits: list[str] = []
    for fa in item_a.get("files", []):
        for fb in item_b.get("files", []):
            if paths_overlap(fa, fb):
                file_hits.append(fa if fa == fb else f"{fa} <-> {fb}")
    if file_hits:
        reasons.append(f"arquivos ({', '.join(dedupe_keep_order(file_hits))})")

    contracts_a = set(item_a.get("contracts", []))
    contracts_b = set(item_b.get("contracts", []))
    shared_contracts = sorted(contracts_a & contracts_b)
    if shared_contracts:
        reasons.append(f"contratos ({', '.join(shared_contracts)})")

    return (len(reasons) > 0), reasons


def shares_directory(files_a: list[str], files_b: list[str]) -> bool:
    dirs_a = {posixpath.dirname(f) for f in files_a if posixpath.dirname(f) not in ("", ".")}
    dirs_b = {posixpath.dirname(f) for f in files_b if posixpath.dirname(f) not in ("", ".")}
    return bool(dirs_a & dirs_b)


def resolve_state_path(args: argparse.Namespace) -> str:
    state_path = getattr(args, "state", None) or os.environ.get("HYBRID_QUEUE_STATE")
    if not state_path:
        fail_cli(
            "Informe --state <ArtifactDirectory>/scratch/hybrid-queue.json "
            "ou defina HYBRID_QUEUE_STATE."
        )
    return os.path.abspath(os.path.expanduser(state_path))


def load_state(state_path: str) -> dict[str, Any]:
    if not os.path.exists(state_path):
        fail_cli(f"Arquivo de fila não encontrado: {state_path}. Rode 'init' primeiro.")
    try:
        with open(state_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        fail_cli(f"Erro ao ler estado '{state_path}': {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        fail_cli(f"Formato inválido em '{state_path}'.")
    return data


def save_state(state_path: str, data: dict[str, Any]) -> None:
    parent_dir = os.path.dirname(state_path)
    os.makedirs(parent_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".tmp-hybrid-queue-",
        suffix=".json",
        dir=parent_dir,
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


def fail_cli(message: str, code: int = 1) -> None:
    print(f"ERRO: {message}", file=sys.stderr)
    raise SystemExit(code)


def find_item(data: dict[str, Any], item_id: str) -> dict[str, Any]:
    for item in data["items"]:
        if item.get("id") == item_id:
            return item
    fail_cli(f"Item '{item_id}' não encontrado na fila.")


def items_by_id(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in data["items"]}


def is_ready_to_start(item: dict[str, Any], lookup: dict[str, dict[str, Any]]) -> bool:
    if item.get("status") != "na_fila":
        return False
    return all(lookup.get(dep, {}).get("status") == "concluido" for dep in item.get("deps", []))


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
        if other.get("status") == "concluido":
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


def cmd_init(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    if args.max_worktrees < 1:
        fail_cli("--max-worktrees deve ser >= 1.")
    if os.path.exists(state_path) and not args.force:
        fail_cli(f"Fila já existe em {state_path}. Use --force para recriar.")
    state = {
        "version": 1,
        "max_parallel_worktrees": args.max_worktrees,
        "created_at": now_iso(),
        "items": [],
    }
    save_state(state_path, state)
    print(f"Fila inicializada em {state_path} (max_parallel_worktrees={args.max_worktrees}).")


def cmd_add(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    lookup = items_by_id(data)

    item_id = args.id.strip()
    if not item_id:
        fail_cli("--id não pode ser vazio.")
    if item_id in lookup:
        fail_cli(f"Já existe um item com id '{item_id}'.")

    files = parse_csv_list(args.files, normalize_paths=True)
    if not files:
        fail_cli("--files deve conter ao menos um arquivo ou caminho alvo.")

    contracts = parse_csv_list(args.contracts)
    deps = parse_csv_list(args.deps)
    for dep in deps:
        if dep not in lookup:
            fail_cli(f"Dependência '{dep}' não existe na fila.")

    acceptance = [cmd.strip() for cmd in args.acceptance if cmd.strip()]
    if not acceptance:
        fail_cli("--acceptance deve conter ao menos um comando executável.")

    initial_status = "aguardando_aprovacao" if args.risk == "high" else "na_fila"
    new_item: dict[str, Any] = {
        "id": item_id,
        "title": args.title.strip(),
        "files": files,
        "contracts": contracts,
        "deps": deps,
        "acceptance": acceptance,
        "risk": args.risk,
        "status": initial_status,
        "mode": None,
        "attempts": 0,
        "worktree": None,
        "notes": "",
        "updated_at": now_iso(),
    }

    overlap_warnings = apply_auto_dependencies(new_item, data["items"])
    data["items"].append(new_item)
    save_state(state_path, data)

    print(f"Item '{item_id}' adicionado com status '{initial_status}' (risco={args.risk}).")
    if overlap_warnings:
        print(
            "AVISO [auto-dependência]: sobreposição detectada; dependências adicionadas -> "
            + ", ".join(overlap_warnings)
        )


def cmd_approve(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    item = find_item(data, args.id)
    if item["status"] != "aguardando_aprovacao":
        fail_cli(
            f"Item '{item['id']}' está em '{item['status']}'; "
            "só é possível aprovar itens em 'aguardando_aprovacao'."
        )
    item["status"] = "na_fila"
    item["updated_at"] = now_iso()
    save_state(state_path, data)
    print(f"Item '{item['id']}' aprovado -> 'na_fila'.")


def cmd_start(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    lookup = items_by_id(data)
    item = find_item(data, args.id)

    if item["status"] != "na_fila":
        fail_cli(
            f"Não é possível iniciar '{item['id']}': status atual é '{item['status']}' "
            "(exige 'na_fila')."
        )

    pending_deps = [
        f"{dep}({lookup.get(dep, {}).get('status', 'ausente')})"
        for dep in item.get("deps", [])
        if lookup.get(dep, {}).get("status") != "concluido"
    ]
    if pending_deps:
        fail_cli(
            f"Item '{item['id']}' aguarda dependências não concluídas: {', '.join(pending_deps)}."
        )

    running = [it for it in data["items"] if it.get("status") == "executando"]
    mode = args.mode
    if mode == "serial":
        running_serial = [it["id"] for it in running if it.get("mode") == "serial"]
        if running_serial:
            fail_cli(
                f"Modo serial ocupado por: {', '.join(running_serial)}. "
                "Finalize ou mova para 'validando' antes de iniciar outro item serial."
            )
    else:
        max_wt = int(data.get("max_parallel_worktrees", DEFAULT_MAX_WORKTREES))
        running_wt = [it for it in running if it.get("mode") == "worktree"]
        if len(running_wt) >= max_wt:
            fail_cli(
                f"Teto de worktrees paralelas atingido ({len(running_wt)}/{max_wt}): "
                f"{', '.join(it['id'] for it in running_wt)}."
            )

    for other in running:
        overlaps, reasons = items_overlap(item, other)
        if overlaps:
            fail_cli(
                f"Conflito com item em execução '{other['id']}': {'; '.join(reasons)}."
            )

    item["status"] = "executando"
    item["mode"] = mode
    item["worktree"] = args.worktree.strip() if args.worktree else None
    item["updated_at"] = now_iso()
    save_state(state_path, data)
    wt_info = f", worktree={item['worktree']}" if item["worktree"] else ""
    print(f"Item '{item['id']}' iniciado -> 'executando' (mode={mode}{wt_info}).")


def cmd_validating(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    item = find_item(data, args.id)
    if item["status"] != "executando":
        fail_cli(
            f"Item '{item['id']}' está em '{item['status']}'; "
            "só é possível mover para 'validando' a partir de 'executando'."
        )
    item["status"] = "validando"
    item["updated_at"] = now_iso()
    save_state(state_path, data)
    print(
        f"Item '{item['id']}' -> 'validando'. "
        "Revise o git diff e execute os critérios de aceite no sandbox: "
        + " | ".join(item.get("acceptance", []))
    )
    if item.get("risk") in ("medium", "high"):
        print(
            "Gate adversarial obrigatório: revise plano x git diff com evidência "
            "arquivo:linha e veredito GO (done), RESHAPE (fail) ou KILL (replan)."
        )


def cmd_done(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    item = find_item(data, args.id)
    if item["status"] != "validando" and not args.force:
        fail_cli(
            f"Item '{item['id']}' está em '{item['status']}'; "
            "mova para 'validando' e rode os testes no sandbox antes de concluir "
            "(ou use --force)."
        )
    if item["status"] == "concluido":
        print(f"Item '{item['id']}' já estava 'concluido'.")
        return

    item["status"] = "concluido"
    item["updated_at"] = now_iso()
    save_state(state_path, data)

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
        if other.get("status") in ("concluido", "bloqueado"):
            continue
        related = (
            item["id"] in other.get("deps", [])
            or bool(set(item.get("contracts", [])) & set(other.get("contracts", [])))
            or shares_directory(item.get("files", []), other.get("files", []))
            or items_overlap(item, other)[0]
        )
        if related:
            stale_candidates.append(f"{other['id']} ({other['status']})")

    print(f"Item '{item['id']}' -> 'concluido'.")
    if unblocked:
        print("Desbloqueados e prontos para 'start': " + ", ".join(unblocked))
    if stale_candidates:
        print(
            "AVISO [revalidação de contexto]: confira o git diff antes de despachar os itens "
            "relacionados -> " + ", ".join(stale_candidates)
        )


def cmd_fail(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    item = find_item(data, args.id)
    if item["status"] not in ("executando", "validando"):
        fail_cli(
            f"Item '{item['id']}' está em '{item['status']}'; "
            "só é possível registrar falha em 'executando' ou 'validando'."
        )

    reason = args.reason.strip()
    if not reason:
        fail_cli("--reason não pode ser vazio.")

    item["attempts"] = int(item.get("attempts", 0)) + 1
    item["mode"] = None
    item["worktree"] = None
    item["updated_at"] = now_iso()
    append_note(item, f"[tentativa {item['attempts']}] {reason}")

    if item["attempts"] < MAX_ATTEMPTS:
        item["status"] = "na_fila"
        save_state(state_path, data)
        remaining = MAX_ATTEMPTS - item["attempts"]
        print(
            f"Falha registrada em '{item['id']}' ({item['attempts']}/{MAX_ATTEMPTS}); "
            f"voltou para 'na_fila' ({remaining} tentativa restante)."
        )
        return

    item["status"] = "bloqueado"
    newly_blocked: list[str] = []
    frontier = [item["id"]]
    seen = {item["id"]}
    while frontier:
        current = frontier.pop(0)
        for other in data["items"]:
            if other["id"] in seen:
                continue
            if other.get("status") == "concluido":
                continue
            if current in other.get("deps", []):
                seen.add(other["id"])
                frontier.append(other["id"])
                if other.get("status") != "bloqueado":
                    other["status"] = "bloqueado"
                    other["mode"] = None
                    other["worktree"] = None
                    other["updated_at"] = now_iso()
                    append_note(other, f"bloqueado por falha em {current}")
                    newly_blocked.append(other["id"])

    save_state(state_path, data)
    print(f"Item '{item['id']}' atingiu {MAX_ATTEMPTS} falhas -> 'bloqueado' (precisa de 'replan').")
    if newly_blocked:
        print("Dependentes bloqueados em cascata: " + ", ".join(newly_blocked))


def cmd_replan(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    lookup = items_by_id(data)
    item = find_item(data, args.id)

    if item["status"] == "concluido":
        fail_cli(f"Item '{item['id']}' já está 'concluido'.")

    if args.title is not None:
        title = args.title.strip()
        if not title:
            fail_cli("--title não pode ser vazio.")
        item["title"] = title
    if args.files is not None:
        files = parse_csv_list(args.files, normalize_paths=True)
        if not files:
            fail_cli("--files deve conter ao menos um caminho válido.")
        item["files"] = files
    if args.contracts is not None:
        item["contracts"] = parse_csv_list(args.contracts)
    if args.deps is not None:
        deps = parse_csv_list(args.deps)
        for dep in deps:
            if dep == item["id"]:
                fail_cli("Item não pode depender de si mesmo.")
            if dep not in lookup:
                fail_cli(f"Dependência '{dep}' não existe na fila.")
            if depends_on_transitively(dep, item["id"], lookup):
                fail_cli(f"Dependência '{dep}' criaria ciclo com '{item['id']}'.")
        item["deps"] = deps
    if args.acceptance:
        acceptance = [cmd.strip() for cmd in args.acceptance if cmd.strip()]
        if not acceptance:
            fail_cli("--acceptance não pode conter apenas strings vazias.")
        item["acceptance"] = acceptance
    if args.risk is not None:
        item["risk"] = args.risk

    item["attempts"] = 0
    item["mode"] = None
    item["worktree"] = None
    item["status"] = "aguardando_aprovacao" if item["risk"] == "high" else "na_fila"
    item["updated_at"] = now_iso()
    append_note(item, f"[replan] redefinido para '{item['status']}'")

    overlap_warnings = apply_auto_dependencies(item, data["items"])

    unblocked_dependents: list[str] = []
    changed = True
    while changed:
        changed = False
        lookup = items_by_id(data)
        for other in data["items"]:
            if other["id"] == item["id"]:
                continue
            if other.get("status") != "bloqueado":
                continue
            if int(other.get("attempts", 0)) >= MAX_ATTEMPTS:
                continue
            if item["id"] not in other.get("deps", []) and not any(
                dep in unblocked_dependents for dep in other.get("deps", [])
            ):
                continue
            if any(lookup.get(dep, {}).get("status") == "bloqueado" for dep in other.get("deps", [])):
                continue
            other["status"] = (
                "aguardando_aprovacao" if other.get("risk") == "high" else "na_fila"
            )
            other["updated_at"] = now_iso()
            append_note(other, f"[replan] desbloqueado após replan de {item['id']}")
            unblocked_dependents.append(other["id"])
            changed = True

    save_state(state_path, data)
    print(f"Item '{item['id']}' replanejado -> '{item['status']}' (attempts=0).")
    if overlap_warnings:
        print(
            "AVISO [auto-dependência]: sobreposição detectada -> "
            + ", ".join(overlap_warnings)
        )
    if unblocked_dependents:
        print("Dependentes desbloqueados: " + ", ".join(unblocked_dependents))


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
    print(
        f"Fila híbrida ({len(data['items'])} itens | "
        f"max_worktrees={data.get('max_parallel_worktrees', DEFAULT_MAX_WORKTREES)}): "
        f"{summary or 'vazia'}"
    )
    for item in data["items"]:
        deps = ",".join(item.get("deps", [])) or "-"
        mode = item.get("mode") or "-"
        files = ",".join(item.get("files", []))
        print(
            f"- [{item['status']}] {item['id']} | {item['title']} "
            f"| risk={item['risk']} | mode={mode} | tent={item['attempts']}/{MAX_ATTEMPTS} "
            f"| deps={deps} | files={files}"
        )


def cmd_prompt(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    item = find_item(data, args.id)

    lines = [
        f"Objetivo: {item['title']}",
        f"Risco: {item['risk']}",
        "Arquivos permitidos: " + ", ".join(item.get("files", [])),
    ]
    contracts = item.get("contracts", [])
    if contracts:
        lines.append("Contratos: " + ", ".join(contracts))
    if args.plan:
        lines.append(f"Plano: {args.plan}")
    if args.constraint:
        lines.append(f"Restrição: {args.constraint}")
    lines.append("Critério de aceite:")
    for cmd in item.get("acceptance", []):
        lines.append(f"- {cmd}")
    if args.report:
        lines.append(
            f"Ao final, grave o relatório em {args.report} com o JSON estruturado exato: "
            '{"status":"success|failed","files_changed":[],"changes":[],'
            '"tests":{"passed":0,"failed":0},"pending":[]}'
        )
    if args.report:
        lines.append(
            "Altere apenas os arquivos listados (além do arquivo de relatório) "
            "e responda em <= 5 linhas."
        )
    else:
        lines.append("Altere apenas os arquivos listados e responda em <= 5 linhas.")
    print("\n".join(lines))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--state",
        default=argparse.SUPPRESS,
        help="Caminho do JSON de estado (ou env HYBRID_QUEUE_STATE).",
    )

    parser = argparse.ArgumentParser(
        description="Gerenciador de estado e travas da fila híbrida.",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", parents=[common], help="Inicializa a fila.")
    p_init.add_argument("--max-worktrees", type=int, default=DEFAULT_MAX_WORKTREES)
    p_init.add_argument("--force", action="store_true")
    p_init.set_defaults(func=cmd_init)

    p_add = sub.add_parser("add", parents=[common], help="Adiciona um item à fila.")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--files", required=True, help="Arquivos/caminhos separados por vírgula.")
    p_add.add_argument(
        "--acceptance",
        action="append",
        required=True,
        help="Comando executável de aceite (pode repetir).",
    )
    p_add.add_argument("--contracts", default="")
    p_add.add_argument("--deps", default="")
    p_add.add_argument("--risk", choices=VALID_RISKS, default="low")
    p_add.set_defaults(func=cmd_add)

    p_approve = sub.add_parser(
        "approve", parents=[common], help="Aprova item de risco alto para execução."
    )
    p_approve.add_argument("--id", required=True)
    p_approve.set_defaults(func=cmd_approve)

    p_start = sub.add_parser("start", parents=[common], help="Inicia execução de um item.")
    p_start.add_argument("--id", required=True)
    p_start.add_argument("--mode", choices=VALID_MODES, default="serial")
    p_start.add_argument("--worktree", default=None)
    p_start.set_defaults(func=cmd_start)

    p_val = sub.add_parser(
        "validating", parents=[common], help="Move item para revisão e validação no sandbox."
    )
    p_val.add_argument("--id", required=True)
    p_val.set_defaults(func=cmd_validating)

    p_done = sub.add_parser("done", parents=[common], help="Conclui item validado.")
    p_done.add_argument("--id", required=True)
    p_done.add_argument("--force", action="store_true")
    p_done.set_defaults(func=cmd_done)

    p_fail = sub.add_parser("fail", parents=[common], help="Registra falha de tentativa.")
    p_fail.add_argument("--id", required=True)
    p_fail.add_argument("--reason", required=True)
    p_fail.set_defaults(func=cmd_fail)

    p_replan = sub.add_parser(
        "replan", parents=[common], help="Replaneja item bloqueado ou pendente e reseta tentativas."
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
        "prompt", parents=[common], help="Imprime prompt enxuto (context pruning) para um item."
    )
    p_prompt.add_argument("--id", required=True)
    p_prompt.add_argument("--plan", default=None)
    p_prompt.add_argument("--constraint", default=None)
    p_prompt.add_argument("--report", default=None)
    p_prompt.set_defaults(func=cmd_prompt)

    p_status = sub.add_parser("status", parents=[common], help="Exibe status da fila.")
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=cmd_status)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
