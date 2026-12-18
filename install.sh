#!/usr/bin/env bash
set -euo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
TS=$(date +%Y%m%d%H%M%S)

PLANNER=gemini
WORKER=""
DRY_RUN=0
UNINSTALL=0
CHECK=0

usage() {
  cat <<'EOF'
Usage: install.sh [options]

Options:
  --planner <name>   Planner to configure: gemini (default), claude, codex, none
  --worker <name>    Default executor: deepseek, claude, codex, aider
  --dry-run          Print actions without changing anything
  --check            Verify installed symlinks/configuration without modifying anything
  --uninstall        Remove the symlinks created by this installer
  -h, --help         Show this help and exit
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h | --help)
      usage
      exit 0
      ;;
    --planner)
      [ "$#" -ge 2 ] || { echo "install.sh: --planner requires an argument" >&2; exit 1; }
      PLANNER=$2
      shift 2
      ;;
    --worker)
      [ "$#" -ge 2 ] || { echo "install.sh: --worker requires an argument" >&2; exit 1; }
      WORKER=$2
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --check)
      CHECK=1
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    *)
      echo "install.sh: unknown option '$1'" >&2
      usage >&2
      exit 1
      ;;
  esac
done

case "$PLANNER" in
  gemini | claude | codex | none) ;;
  *)
    echo "install.sh: invalid planner '$PLANNER' (expected gemini, claude, codex or none)" >&2
    exit 1
    ;;
esac

if [ -n "$WORKER" ]; then
  case "$WORKER" in
    deepseek | claude | codex | aider) ;;
    *)
      echo "install.sh: invalid worker '$WORKER' (expected deepseek, claude, codex or aider)" >&2
      exit 1
      ;;
  esac
fi

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

backup_target() {
  local target=$1
  if [ -e "$target" ] || [ -L "$target" ]; then
    local backup_dir="$HOME/.local/state/hybrid-workflow/backups"
    local rel="${target#"$HOME"/}"
    rel="${rel#/}"
    local key="${rel//\//__}"
    local backup="$backup_dir/${key}.bak.$TS"
    if [ "$DRY_RUN" -eq 1 ]; then
      printf '[dry-run] mkdir -p %s\n' "$backup_dir"
    else
      mkdir -p "$backup_dir"
    fi
    run mv "$target" "$backup"
    echo "backup: $backup"
  fi
}

link_path() {
  local target=$1
  local source=$2
  local current=""
  if [ -L "$target" ]; then
    current=$(readlink -f "$target" || true)
  fi
  if [ -n "$current" ] && [ "$current" = "$(readlink -f "$source")" ]; then
    echo "ok: $target"
    return 0
  fi
  run mkdir -p "$(dirname "$target")"
  backup_target "$target"
  run ln -s "$source" "$target"
  echo "link: $target -> $source"
}

remove_link() {
  local target=$1
  if [ ! -L "$target" ]; then
    return 0
  fi
  local resolved
  resolved=$(readlink -f "$target" || true)
  case "$resolved" in
    "$REPO_DIR"/*)
      run rm -f "$target"
      echo "removed: $target"
      ;;
    *)
      echo "skip (external symlink): $target -> $(readlink "$target")" >&2
      ;;
  esac
}

write_worker() {
  local env_file="$HOME/.config/hybrid-workflow/env"
  run mkdir -p "$(dirname "$env_file")"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] set HYBRID_WORKER=$WORKER in $env_file"
    return 0
  fi
  touch "$env_file"
  local tmp="$env_file.tmp.$$"
  grep -v '^HYBRID_WORKER=' "$env_file" >"$tmp" || true
  printf 'HYBRID_WORKER=%s\n' "$WORKER" >>"$tmp"
  mv "$tmp" "$env_file"
  echo "worker: $WORKER ($env_file)"
}

update_hooks() {
  local hooks="$HOME/.gemini/config/hooks.json"
  local guard="$HOME/.agents/skills/hybrid-workflow/scripts/hook_guard.py"
  if [ ! -f "$hooks" ]; then
    echo "skip hooks.json (not found)"
    return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] update hybrid-queue-guard in $hooks -> python3 $guard"
    return 0
  fi
  python3 - "$hooks" "$guard" <<'PY'
import json
import os
import sys
import tempfile

path, guard = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as fh:
    data = json.load(fh)
if not isinstance(data, dict):
    raise SystemExit("hooks.json: root is not an object")

original = json.dumps(data, ensure_ascii=False, indent=2) + "\n"

defaults = {
    "PreInvocation": [
        {"type": "command", "command": f"python3 {guard}", "timeout": 5}
    ],
    "PreToolUse": [
        {
            "matcher": "edit_file|write_file|replace_file_content|multi_replace_file_content|write_to_file",
            "hooks": [
                {"type": "command", "command": f"python3 {guard}", "timeout": 5}
            ],
        }
    ],
    "Stop": [{"type": "command", "command": f"python3 {guard}", "timeout": 5}],
}

section = data.get("hybrid-queue-guard")
if not isinstance(section, dict):
    section = {}

found = False


def rewrite(node):
    global found
    if isinstance(node, dict):
        if (
            node.get("type") == "command"
            and isinstance(node.get("command"), str)
            and "hook_guard.py" in node["command"]
        ):
            found = True
            node["command"] = f"python3 {guard}"
        for value in node.values():
            rewrite(value)
    elif isinstance(node, list):
        for value in node:
            rewrite(value)


rewrite(section)
if not found:
    for event, entries in defaults.items():
        section.setdefault(event, entries)
section.setdefault("enabled", True)
data["hybrid-queue-guard"] = section

updated = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
if updated == original:
    print(f"ok: {path}")
    raise SystemExit(0)

directory = os.path.dirname(path)
fd, tmp = tempfile.mkstemp(prefix=".hooks-", suffix=".json", dir=directory)
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    fh.write(updated)
os.replace(tmp, path)
print(f"updated: {path}")
PY
}

AGENTS_SKILL="$HOME/.agents/skills/hybrid-workflow"
GEMINI_SKILL="$HOME/.gemini/config/skills/hybrid-workflow"

check_link() {
  local target=$1
  local expected=$2
  local expected_resolved resolved
  expected_resolved=$(readlink -f "$expected" || true)
  if [ -z "$expected_resolved" ] || [ ! -e "$expected_resolved" ]; then
    echo "FAIL: expected target missing: $expected"
    CHECK_FAILED=1
    return 0
  fi
  if [ ! -L "$target" ]; then
    echo "FAIL: $target (symlink not found)"
    CHECK_FAILED=1
    return 0
  fi
  resolved=$(readlink -f "$target" || true)
  if [ -z "$resolved" ] || [ ! -e "$resolved" ]; then
    echo "FAIL: $target (broken symlink -> $(readlink "$target" || true))"
    CHECK_FAILED=1
    return 0
  fi
  if [ "$resolved" != "$expected_resolved" ]; then
    echo "FAIL: $target -> $resolved (expected $expected_resolved)"
    CHECK_FAILED=1
    return 0
  fi
  echo "OK: $target -> $resolved"
}

check_no_legacy_link() {
  local target="$HOME/.agents/skills/hybrid-queue"
  if [ -L "$target" ]; then
    local resolved
    resolved=$(readlink -f "$target" || true)
    case "$resolved" in
      "$REPO_DIR"/*)
        echo "FAIL: legacy symlink still present: $target"
        CHECK_FAILED=1
        return 0
        ;;
    esac
  fi
  echo "OK: legacy symlink absent ($target)"
}

check_hooks() {
  local hooks="$HOME/.gemini/config/hooks.json"
  local guard="$HOME/.agents/skills/hybrid-workflow/scripts/hook_guard.py"
  local detail
  if [ ! -f "$hooks" ]; then
    echo "FAIL: hooks.json not found: $hooks"
    CHECK_FAILED=1
    return 0
  fi
  if detail=$(python3 - "$hooks" "$guard" <<'PY'
import json
import os
import sys

path, guard = sys.argv[1], sys.argv[2]
try:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
except Exception as exc:
    print(f"invalid JSON: {exc}")
    raise SystemExit(1)
if not isinstance(data, dict) or "hybrid-queue-guard" not in data:
    print("missing key hybrid-queue-guard")
    raise SystemExit(1)
section = data["hybrid-queue-guard"]
if not isinstance(section, dict):
    print("hybrid-queue-guard is not an object")
    raise SystemExit(1)
if section.get("enabled") is not True:
    print(f"hybrid-queue-guard.enabled is not true: {section.get('enabled')!r}")
    raise SystemExit(1)
if not os.path.isfile(guard):
    print(f"hook guard missing: {guard}")
    raise SystemExit(1)


def collect_commands(node):
    out = []
    if isinstance(node, dict):
        if node.get("type") == "command" and isinstance(node.get("command"), str):
            out.append(node["command"])
        for value in node.values():
            out.extend(collect_commands(value))
    elif isinstance(node, list):
        for value in node:
            out.extend(collect_commands(value))
    return out


for event in ("PreInvocation", "PreToolUse", "Stop"):
    if event not in section:
        print(f"missing event {event}")
        raise SystemExit(1)
    commands = collect_commands(section[event])
    if not any(guard in cmd for cmd in commands):
        print(f"{event} does not reference {guard}")
        raise SystemExit(1)
PY
  ); then
    echo "OK: hooks.json ($hooks)"
  else
    echo "FAIL: hooks.json ($hooks): $detail"
    CHECK_FAILED=1
  fi
}

run_check() {
  CHECK_FAILED=0
  check_link "$HOME/.local/bin/herdr-dispatch" "$REPO_DIR/bin/herdr-dispatch"
  check_link "$AGENTS_SKILL" "$REPO_DIR/skill"
  check_no_legacy_link
  case "$PLANNER" in
    gemini)
      check_link "$GEMINI_SKILL" "$AGENTS_SKILL"
      check_link "$HOME/.gemini/config/GEMINI.md" "$REPO_DIR/rules/global-rule.md"
      check_hooks
      ;;
    claude)
      check_link "$HOME/.claude/CLAUDE.md" "$REPO_DIR/rules/global-rule.md"
      ;;
    codex)
      check_link "$HOME/.codex/AGENTS.md" "$REPO_DIR/rules/global-rule.md"
      ;;
  esac
  if [ "$CHECK_FAILED" -eq 0 ]; then
    echo "check: all ok (planner=$PLANNER)"
    return 0
  fi
  echo "check: failed (planner=$PLANNER)"
  return 1
}

if [ "$CHECK" -eq 1 ]; then
  if run_check; then
    exit 0
  fi
  exit 1
fi

if [ "$UNINSTALL" -eq 1 ]; then
  remove_link "$GEMINI_SKILL"
  remove_link "$HOME/.gemini/config/GEMINI.md"
  remove_link "$HOME/.claude/CLAUDE.md"
  remove_link "$HOME/.codex/AGENTS.md"
  remove_link "$HOME/.agents/skills/hybrid-queue"
  remove_link "$AGENTS_SKILL"
  remove_link "$HOME/.local/bin/herdr-dispatch"
  echo "uninstall: symlinks removed; .bak.* backups and hooks.json were left untouched"
  exit 0
fi

link_path "$AGENTS_SKILL" "$REPO_DIR/skill"
remove_link "$HOME/.agents/skills/hybrid-queue"
link_path "$HOME/.local/bin/herdr-dispatch" "$REPO_DIR/bin/herdr-dispatch"

case "$PLANNER" in
  gemini)
    link_path "$GEMINI_SKILL" "$AGENTS_SKILL"
    link_path "$HOME/.gemini/config/GEMINI.md" "$REPO_DIR/rules/global-rule.md"
    update_hooks
    ;;
  claude)
    link_path "$HOME/.claude/CLAUDE.md" "$REPO_DIR/rules/global-rule.md"
    ;;
  codex)
    link_path "$HOME/.codex/AGENTS.md" "$REPO_DIR/rules/global-rule.md"
    ;;
  none) ;;
esac

if [ -n "$WORKER" ]; then
  write_worker
fi

echo "install: done (planner=$PLANNER)"
