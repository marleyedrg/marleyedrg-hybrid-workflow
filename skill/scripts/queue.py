#!/usr/bin/env python3
"""CLI manager for the hybrid-queue workflow state and deterministic guards."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from typing import Any

VALID_RISKS = ("low", "medium", "high")
VALID_MODES = ("serial", "worktree", "parallel")
DEFAULT_MAX_FILES_PER_SLICE = 3
PLAN_PLACEHOLDER_TOKENS = ("-", "—", "–")
PLAN_SLICE_HEADING_RE = re.compile(
    r"^###\s+slice\s+(?P<slice_id>[A-Za-z0-9_.-]+)(?:\s*[—–\-:]\s*(?P<title>.+?))?\s*$",
    re.IGNORECASE,
)
PLAN_ANY_HEADING_RE = re.compile(r"^#{1,3}\s+")
PLAN_FIELD_RE = re.compile(
    r"(?<![A-Za-z])(?:\*\*)?"
    r"(?P<label>risk|files|deps|contracts|casos|accept|acceptance|objetivo)"
    r"(?:\*\*)?:(?:\*\*)?",
    re.IGNORECASE,
)
VALID_STATUSES = (
    "na_fila",
    "aguardando_aprovacao",
    "executando",
    "validando",
    "falhou",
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
            label = match.group("label").strip().lower()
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
            match.group("label").strip().lower() == "casos" for match in matches
        )
    return fields


def build_items_from_plan(
    text: str,
    *,
    max_files_per_slice: int,
    allow_wide_slice: bool,
) -> tuple[list[dict[str, Any]], list[str]]:
    raw_slices = parse_plan_slices(text)
    if not raw_slices:
        fail_cli("Nenhuma fatia '### Slice <id>' encontrada no plano.")

    seen_ids: set[str] = set()
    for raw_slice in raw_slices:
        slice_id = raw_slice["id"]
        if slice_id in seen_ids:
            fail_cli(f"Fatia duplicada no plano: '{slice_id}'.")
        seen_ids.add(slice_id)

    items: list[dict[str, Any]] = []
    for raw_slice in raw_slices:
        slice_id = raw_slice["id"]
        fields = parse_slice_fields(raw_slice["lines"])

        risk = fields["risk"].strip().lower() or "low"
        if risk not in VALID_RISKS:
            fail_cli(
                f"Fatia '{slice_id}': risk inválido '{fields['risk']}' "
                f"(use: {', '.join(VALID_RISKS)})."
            )

        files = parse_plan_csv(fields["files"], normalize_paths=True)
        if not files:
            fail_cli(f"Fatia '{slice_id}': campo **Files:** ausente ou vazio.")
        if len(files) > max_files_per_slice and not allow_wide_slice:
            fail_cli(
                f"Fatia '{slice_id}' excede o teto de {max_files_per_slice} arquivos "
                f"({len(files)}): {', '.join(files)}. Use --allow-wide-slice para exceção explícita."
            )

        acceptance = fields["acceptance"]
        if not acceptance:
            fail_cli(f"Fatia '{slice_id}': campo **Accept:** ausente ou vazio.")

        deps = parse_plan_csv(fields["deps"])
        for dep in deps:
            if dep == slice_id:
                fail_cli(f"Fatia '{slice_id}' não pode depender de si mesma.")
            if dep not in seen_ids:
                fail_cli(f"Fatia '{slice_id}': dependência '{dep}' não existe no plano.")

        initial_status = "aguardando_aprovacao" if risk == "high" else "na_fila"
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
                "status": initial_status,
                "mode": None,
                "attempts": 0,
                "worktree": None,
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
        fail_cli("--max-worktrees deve ser >= 1.")
    if args.max_files_per_slice < 1:
        fail_cli("--max-files-per-slice deve ser >= 1.")
    if os.path.exists(state_path) and not args.force:
        fail_cli(f"Fila já existe em {state_path}. Use --force para recriar.")

    items: list[dict[str, Any]] = []
    overlap_warnings: list[str] = []
    if args.from_plan:
        plan_path = os.path.abspath(os.path.expanduser(args.from_plan))
        try:
            with open(plan_path, "r", encoding="utf-8") as fh:
                plan_text = fh.read()
        except OSError as exc:
            fail_cli(f"Erro ao ler plano '{plan_path}': {exc}")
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
    print(f"Fila inicializada em {state_path} (max_parallel_worktrees={args.max_worktrees}).")
    if args.from_plan:
        summary = ", ".join(f"{item['id']}({item['status']})" for item in items)
        print(f"Itens carregados do plano ({len(items)}): {summary}")
        if overlap_warnings:
            print(
                "AVISO [auto-dependência]: sobreposição detectada; dependências adicionadas -> "
                + ", ".join(overlap_warnings)
            )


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
        "casos": [],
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
    retry = bool(getattr(args, "retry", False))
    current_attempts = int(item.get("attempts", 0) or 0)
    has_prior = bool(item.get("baseline")) or current_attempts > 0

    if retry:
        if item["status"] == "concluido":
            fail_cli(f"Não é possível reiniciar '{item['id']}': status atual é 'concluido'.")
        if item["status"] not in ("na_fila", "executando", "validando", "falhou") and not has_prior:
            fail_cli(
                f"Não é possível reiniciar '{item['id']}': status atual é '{item['status']}'."
            )
    elif item["status"] != "na_fila":
        fail_cli(
            f"Não é possível iniciar '{item['id']}': status atual é '{item['status']}' "
            "(exige 'na_fila')."
        )

    if not retry or item["status"] == "na_fila":
        pending_deps = [
            f"{dep}({lookup.get(dep, {}).get('status', 'ausente')})"
            for dep in item.get("deps", [])
            if lookup.get(dep, {}).get("status") != "concluido"
        ]
        if pending_deps:
            fail_cli(
                f"Item '{item['id']}' aguarda dependências não concluídas: {', '.join(pending_deps)}."
            )

    all_running = [it for it in data["items"] if it.get("status") == "executando"]
    running = [it for it in all_running if it["id"] != item["id"]]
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
        running_wt = [it for it in running if it.get("mode") in ("worktree", "parallel")]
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

    baseline_raw = getattr(args, "baseline", None)
    if baseline_raw is not None:
        baseline_raw = baseline_raw.strip()
        if not baseline_raw:
            fail_cli("--baseline não pode ser vazio.", code=2)
        repo = (getattr(args, "repo", None) or ".").strip() or "."
        if not retry:
            status_proc = subprocess.run(
                ["git", "-C", repo, "status", "--porcelain"],
                capture_output=True,
                text=True,
            )
            if status_proc.returncode != 0:
                fail_cli(
                    f"Erro ao verificar git em '{repo}': {status_proc.stderr.strip()}",
                    code=2,
                )
            if status_proc.stdout.strip():
                fail_cli("árvore suja: faça commit ou stash antes de iniciar", code=2)
        rev_proc = subprocess.run(
            ["git", "-C", repo, "rev-parse", "--verify", f"{baseline_raw}^{{commit}}"],
            capture_output=True,
            text=True,
        )
        if rev_proc.returncode != 0:
            fail_cli(f"baseline inválido: '{baseline_raw}'.", code=2)
        item["baseline"] = rev_proc.stdout.strip()

    if retry:
        if item.get("baseline"):
            print(
                f"rollback (Executor): git reset --hard {item['baseline']} "
                "&& git clean -fd (somente na branch de trabalho)"
            )
        next_attempt = current_attempts + 1
        if next_attempt > MAX_ATTEMPTS:
            fail_cli(
                f"máx. {MAX_ATTEMPTS} tentativas: replaneje a fatia (revisão tNr2) "
                "ou devolva ao usuário",
                code=2,
            )
        item["attempts"] = next_attempt
    elif baseline_raw is not None and current_attempts == 0:
        item["attempts"] = 1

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
    if item.get("baseline") and not item.get("recorded"):
        fail_cli(
            f"Item '{item['id']}' tem baseline e exige 'record' (com contratos/desvios) "
            "ou 'record --none' antes de 'done'.",
            code=2,
        )

    item["status"] = "concluido"
    commit = getattr(args, "commit", None)
    if commit is not None:
        item["commit"] = commit.strip() or None
    item["updated_at"] = now_iso()
    data["slices_since_compact"] = int(data.get("slices_since_compact", 0)) + 1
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

    current_attempts = int(item.get("attempts", 0) or 0)
    if item.get("baseline"):
        item["attempts"] = max(current_attempts, 1)
    else:
        item["attempts"] = current_attempts + 1
    item["mode"] = None
    item["worktree"] = None
    item["updated_at"] = now_iso()
    append_note(item, f"[tentativa {item['attempts']}] {reason}")

    if item.get("baseline"):
        print(
            f"rollback (Executor): git reset --hard {item['baseline']} "
            "(somente na branch de trabalho)"
        )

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


def cmd_record(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    item = find_item(data, args.id)
    if item["status"] not in ("executando", "validando"):
        fail_cli(
            f"Item '{item['id']}' está em '{item['status']}'; "
            "só é possível registrar record em 'executando' ou 'validando'."
        )

    contracts = [c.strip() for c in (args.contract or []) if c.strip()]
    deviations = [d.strip() for d in (args.deviation or []) if d.strip()]
    if not args.none and not contracts and not deviations:
        fail_cli("Informe --contract, --deviation ou --none.")

    item["actual_contracts"] = contracts
    item["deviations"] = deviations
    item["recorded"] = True
    item["updated_at"] = now_iso()
    save_state(state_path, data)
    print(
        f"Record registrado em '{item['id']}': contratos={len(contracts)}, "
        f"desvios={len(deviations)}."
    )


def cmd_compacted(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    data["slices_since_compact"] = 0
    data["compacted_at"] = now_iso()
    save_state(state_path, data)
    print("Compactação registrada: slices_since_compact=0.")


def compute_next_action(data: dict[str, Any]) -> str:
    lookup = items_by_id(data)
    for item in data["items"]:
        if item.get("status") == "executando":
            return f"continuar '{item['id']}' (executando)"
    for item in data["items"]:
        if item.get("status") == "validando":
            return f"validar '{item['id']}'"
    for item in data["items"]:
        if is_ready_to_start(item, lookup):
            return f"start '{item['id']}'"
    for item in data["items"]:
        if item.get("status") == "aguardando_aprovacao":
            return f"approve '{item['id']}'"
    for item in data["items"]:
        if item.get("status") == "bloqueado":
            return f"replan '{item['id']}'"
    return "nenhuma ação pendente"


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
        f"Fila híbrida ({len(data['items'])} itens | "
        f"max_worktrees={data.get('max_parallel_worktrees', DEFAULT_MAX_WORKTREES)} | "
        f"slices_since_compact={slices_since_compact}): {summary or 'vazia'}"
    )
    print("id | status | tentativas | baseline | contratos_reais | desvios")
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


def cmd_prompt(args: argparse.Namespace) -> None:
    state_path = resolve_state_path(args)
    data = load_state(state_path)
    lookup = items_by_id(data)
    item = find_item(data, args.id)

    lines = [
        "Regras de escopo:",
        "- Você pode ler outros arquivos; só pode editar os arquivos em "
        "Arquivos permitidos.",
        "- Não altere testes fora de Arquivos permitidos.",
        "- Escreva testes para cada item de Casos: (quando houver).",
        "- Em arquivos de teste existentes, só adicionar linhas "
        "(nunca remover/alterar asserções).",
        "- Não adicionar skip/xfail em testes.",
        "- Rode os critérios de aceite (Accept) antes de finalizar.",
        "Finalize com RELATÓRIO em <= 10 linhas (STATUS, FILES, DEVIATIONS, TESTS, "
        "TESTS_ADDED, NOTES).",
    ]
    objetivo = (item.get("objetivo") or "").strip() or item["title"]
    lines += [
        f"ID: {item['id']}",
        f"Objetivo: {objetivo}",
        f"Risco: {item['risk']}",
        "Arquivos permitidos: " + ", ".join(item.get("files", [])),
    ]
    contracts = item.get("contracts", [])
    if contracts:
        lines.append("Contratos: " + ", ".join(contracts))
    casos = item.get("casos") or []
    if casos:
        lines.append("Casos:")
        for caso in casos:
            lines.append(f"- {caso}")
    for dep_id in item.get("deps", []):
        dep = lookup.get(dep_id)
        if dep and dep.get("actual_contracts"):
            lines.append(
                f"Contratos reais de {dep_id}: " + "; ".join(dep["actual_contracts"])
            )
    if args.plan:
        lines.append(f"Plano: {args.plan}")
    if args.constraint:
        lines.append(f"Restrição: {args.constraint}")
    lines.append("Critério de aceite (Accept):")
    for cmd in item.get("acceptance", []):
        lines.append(f"- {cmd}")
    if args.report:
        lines.append(
            f"Ao final, grave o relatório em {args.report} com o JSON estruturado exato: "
            '{"status":"success|failed","files_changed":[],"changes":[],'
            '"tests":{"passed":0,"failed":0},"pending":[]}'
        )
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
    p_init.add_argument("--from-plan", default=None, help="Cria a fila a partir de um plano Markdown.")
    p_init.add_argument(
        "--max-files-per-slice",
        type=int,
        default=DEFAULT_MAX_FILES_PER_SLICE,
        help="Teto de arquivos por fatia ao usar --from-plan.",
    )
    p_init.add_argument(
        "--allow-wide-slice",
        action="store_true",
        help="Permite fatias com mais arquivos que --max-files-per-slice.",
    )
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
    p_start.add_argument("--baseline", default=None, help="SHA de baseline (exige árvore limpa).")
    p_start.add_argument("--repo", default=".", help="Repositório git para validar baseline.")
    p_start.add_argument(
        "--retry",
        action="store_true",
        help="Reinicia tentativa de fatia já iniciada/falha sem exigir árvore limpa.",
    )
    p_start.set_defaults(func=cmd_start)

    p_val = sub.add_parser(
        "validating", parents=[common], help="Move item para revisão e validação no sandbox."
    )
    p_val.add_argument("--id", required=True)
    p_val.set_defaults(func=cmd_validating)

    p_done = sub.add_parser("done", parents=[common], help="Conclui item validado.")
    p_done.add_argument("--id", required=True)
    p_done.add_argument("--force", action="store_true")
    p_done.add_argument("--commit", default=None, help="SHA do commit de conclusão.")
    p_done.set_defaults(func=cmd_done)

    p_record = sub.add_parser(
        "record", parents=[common], help="Registra contratos reais e desvios da fatia."
    )
    p_record.add_argument("--id", required=True)
    p_record.add_argument("--contract", action="append", default=None)
    p_record.add_argument("--deviation", action="append", default=None)
    p_record.add_argument("--none", action="store_true")
    p_record.set_defaults(func=cmd_record)

    p_compacted = sub.add_parser(
        "compacted", parents=[common], help="Zera slices_since_compact após compactação."
    )
    p_compacted.set_defaults(func=cmd_compacted)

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

    p_show = sub.add_parser(
        "show",
        parents=[common],
        help="Exibe bloco da fatia e prompt de execução (--prompt).",
    )
    p_show.add_argument("--id", required=True)
    p_show.add_argument(
        "--prompt",
        action="store_true",
        help="Inclui prompt de execução com regras de escopo e testes.",
    )
    p_show.add_argument("--plan", default=None)
    p_show.add_argument("--constraint", default=None)
    p_show.add_argument("--report", default=None)
    p_show.set_defaults(func=cmd_prompt)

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
