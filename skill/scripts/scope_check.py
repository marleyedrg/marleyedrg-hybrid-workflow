#!/usr/bin/env python3
"""Verificação determinística de escopo, testes e vermelho para fatias."""

from __future__ import annotations

import argparse
import difflib
import fnmatch
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

DEFAULT_TEST_PATTERNS = (
    "test_*.py",
    "*_test.*",
    "*.spec.*",
    "*.test.*",
    "tests/**",
)
SKIP_MARKERS = (
    "pytest.mark.skip",
    "pytest.mark.xfail",
    "unittest.skip",
    ".skip(",
    ".only(",
    "@Ignore",
    "t.Skip(",
)
SKIP_WORD_MARKERS = (
    ("xit(", re.compile(r"\bxit\(")),
    ("xdescribe(", re.compile(r"\bxdescribe\(")),
)
IMPORT_DECLARATION_RE = re.compile(r"^(?:import\s+\S|from\s+\S+\s+import\s+)")
RED_TAIL_LINES = 15


class ScopeCheckError(Exception):
    pass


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


def parse_csv(raw: str | None, *, normalize_paths: bool = False) -> list[str]:
    if not raw:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for part in raw.split(","):
        val = normalize_rel_path(part) if normalize_paths else part.strip()
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def run_git(repo: str, *args: str, check: bool = False) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise ScopeCheckError(f"git {' '.join(args)} falhou em '{repo}': {detail}")
    return proc


def resolve_repo(repo_arg: str) -> str:
    repo = os.path.abspath(os.path.expanduser(repo_arg))
    if not os.path.isdir(repo):
        raise ScopeCheckError(f"repositório não encontrado: '{repo}'")
    proc = run_git(repo, "rev-parse", "--is-inside-work-tree")
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        raise ScopeCheckError(f"diretório não é um repositório git: '{repo}'")
    return repo


def resolve_baseline(repo: str, baseline: str) -> str:
    raw = (baseline or "").strip()
    if not raw:
        raise ScopeCheckError("--baseline não pode ser vazio.")
    proc = run_git(repo, "rev-parse", "--verify", f"{raw}^{{commit}}")
    if proc.returncode != 0:
        raise ScopeCheckError(f"baseline inválido: '{raw}'.")
    return proc.stdout.strip()


def changed_files(repo: str, baseline: str) -> list[str]:
    diff_proc = run_git(repo, "diff", "--name-only", "--no-renames", baseline)
    if diff_proc.returncode != 0:
        detail = (diff_proc.stderr or diff_proc.stdout).strip()
        raise ScopeCheckError(f"falha ao comparar com baseline: {detail}")
    paths = [normalize_rel_path(line) for line in diff_proc.stdout.splitlines()]
    untracked_proc = run_git(repo, "ls-files", "--others", "--exclude-standard")
    if untracked_proc.returncode != 0:
        detail = (untracked_proc.stderr or untracked_proc.stdout).strip()
        raise ScopeCheckError(f"falha ao listar arquivos untracked: {detail}")
    paths.extend(
        normalize_rel_path(line) for line in untracked_proc.stdout.splitlines()
    )
    return sorted({p for p in paths if p})


def path_matches_pattern(path: str, pattern: str, *, match_basename: bool = True) -> bool:
    pat = pattern.replace("\\", "/").strip()
    if not pat:
        return False
    while pat.startswith("./"):
        pat = pat[2:]
    if pat.endswith("/"):
        return path.startswith(pat)
    if "/" in pat:
        if fnmatch.fnmatchcase(path, pat):
            return True
        if pat.endswith("/**") and path.startswith(pat[:-3].rstrip("/") + "/"):
            return True
        return False
    if path == pat:
        return True
    if match_basename and fnmatch.fnmatchcase(posixpath.basename(path), pat):
        return True
    return False


def is_test_file(path: str, test_patterns: tuple[str, ...]) -> bool:
    return any(path_matches_pattern(path, pat) for pat in test_patterns)


def is_allowed_by_files(path: str, files: list[str]) -> bool:
    for entry in files:
        if path_matches_pattern(path, entry, match_basename=False):
            return True
    return False


def is_ignored(path: str, ignore_patterns: list[str]) -> bool:
    return any(path_matches_pattern(path, pat) for pat in ignore_patterns)


def baseline_content(repo: str, baseline: str, path: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", repo, "show", f"{baseline}:{path}"],
        capture_output=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace")


def current_content(repo: str, path: str) -> str | None:
    full = os.path.join(repo, path)
    if not os.path.isfile(full):
        return None
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def is_import_declaration(line: str) -> bool:
    code = line.strip().split("#", 1)[0].strip()
    return bool(code) and bool(IMPORT_DECLARATION_RE.match(code))


def diff_lines(
    base_text: str | None,
    cur_text: str | None,
    *,
    ignore_import_removals: bool = False,
) -> tuple[bool, list[tuple[int, str]]]:
    base_lines = (base_text or "").splitlines(keepends=True)
    cur_lines = (cur_text or "").splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(None, base_lines, cur_lines, autojunk=False)
    weakened = False
    added: list[tuple[int, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("delete", "replace"):
            removed = base_lines[i1:i2]
            only_imports = bool(removed) and all(
                is_import_declaration(line) for line in removed
            )
            if not (ignore_import_removals and only_imports):
                weakened = True
        if tag in ("insert", "replace"):
            for offset, line in enumerate(cur_lines[j1:j2], start=j1 + 1):
                added.append((offset, line))
    return weakened, added


def find_skip_markers(added: list[tuple[int, str]]) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for lineno, line in added:
        for marker in SKIP_MARKERS:
            if marker in line:
                hits.append((lineno, marker))
                break
        else:
            for label, pattern in SKIP_WORD_MARKERS:
                if pattern.search(line):
                    hits.append((lineno, label))
                    break
    return hits


def red_check(
    repo: str,
    baseline: str,
    changed: list[str],
    test_patterns: tuple[str, ...],
    red_command: str,
) -> tuple[bool, str]:
    temp_root = tempfile.mkdtemp(prefix="scope-check-")
    worktree = os.path.join(temp_root, "wt")
    created = False
    try:
        add_proc = run_git(repo, "worktree", "add", "--detach", worktree, baseline)
        if add_proc.returncode != 0:
            detail = (add_proc.stderr or add_proc.stdout).strip()
            raise ScopeCheckError(f"falha ao criar worktree temporário: {detail}")
        created = True

        for path in changed:
            if not is_test_file(path, test_patterns):
                continue
            src = os.path.join(repo, path)
            if not os.path.isfile(src):
                continue
            dst = os.path.join(worktree, path)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)

        red_proc = subprocess.run(
            red_command,
            shell=True,
            cwd=worktree,
            capture_output=True,
            text=True,
        )
        combined = "\n".join(
            part for part in (red_proc.stdout.strip(), red_proc.stderr.strip()) if part
        )
        tail_lines = combined.splitlines()[-RED_TAIL_LINES:]
        tail = "\n".join(tail_lines)
        if red_proc.returncode == 0:
            return False, tail
        return True, tail
    finally:
        if created:
            run_git(repo, "worktree", "remove", "--force", worktree)
        run_git(repo, "worktree", "prune")
        shutil.rmtree(temp_root, ignore_errors=True)


def run_checks(args: argparse.Namespace) -> dict[str, Any]:
    repo = resolve_repo(args.repo)
    baseline = resolve_baseline(repo, args.baseline)
    files = parse_csv(args.files, normalize_paths=True)
    if not files:
        raise ScopeCheckError("--files deve conter ao menos um arquivo.")
    ignore_patterns = parse_csv(args.ignore, normalize_paths=False)
    if args.tests:
        test_patterns = tuple(parse_csv(args.tests, normalize_paths=False))
    else:
        test_patterns = DEFAULT_TEST_PATTERNS

    changed = changed_files(repo, baseline)
    failures: list[dict[str, str]] = []

    # 1. fora_do_escopo
    for path in changed:
        if is_allowed_by_files(path, files) or is_ignored(path, ignore_patterns):
            continue
        failures.append(
            {
                "check": "fora_do_escopo",
                "reason": f"arquivo alterado fora de --files/--ignore: {path}",
            }
        )

    # 2. teste_enfraquecido and 3. skip_adicionado
    for path in changed:
        if not is_test_file(path, test_patterns):
            continue
        base_text = baseline_content(repo, baseline, path)
        if base_text is None:
            base_for_diff: str | None = None
        else:
            base_for_diff = base_text
        cur_text = current_content(repo, path)
        weakened, added = diff_lines(
            base_for_diff,
            cur_text,
            ignore_import_removals=base_text is not None,
        )
        if base_text is not None and weakened:
            failures.append(
                {
                    "check": "teste_enfraquecido",
                    "reason": (
                        f"teste preexistente com linhas removidas/alteradas: {path} "
                        "(só adição é permitida)"
                    ),
                }
            )
        for lineno, marker in find_skip_markers(added):
            failures.append(
                {
                    "check": "skip_adicionado",
                    "reason": f"marcador de skip/xfail/only adicionado em {path}:{lineno} ({marker})",
                }
            )

    red_tail = ""
    if args.red:
        red_ok, red_tail = red_check(repo, baseline, changed, test_patterns, args.red)
        if not red_ok:
            failures.append(
                {
                    "check": "vermelho",
                    "reason": "testes novos passam sem a implementação (não testam nada)",
                }
            )

    return {
        "ok": len(failures) == 0,
        "baseline": baseline,
        "changed_files": changed,
        "failures": failures,
        "red_output_tail": red_tail,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verifica escopo, integridade de testes e vermelho (baseline)."
    )
    parser.add_argument("--repo", required=True, help="Caminho do repositório git.")
    parser.add_argument("--baseline", required=True, help="SHA/ref de baseline.")
    parser.add_argument("--files", required=True, help="Arquivos permitidos (csv).")
    parser.add_argument("--ignore", default=None, help="Globs ignorados (csv).")
    parser.add_argument("--tests", default=None, help="Globs de testes (csv).")
    parser.add_argument("--red", default=None, help="Comando de teste para checar vermelho.")
    parser.add_argument("--json", action="store_true", help="Saída em JSON.")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        result = run_checks(args)
    except ScopeCheckError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        if result["ok"]:
            print("OK: escopo válido")
        else:
            for failure in result["failures"]:
                print(f"{failure['check']}: {failure['reason']}")
        if args.red and result["red_output_tail"]:
            print("--- últimas linhas da saída do --red ---")
            print(result["red_output_tail"])

    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
