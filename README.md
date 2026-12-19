<p align="center">
  <img src="assets/logo.gif" width="180" alt="Hybrid Workflow logo">
</p>

<p align="center">
  Static SVG: <a href="assets/logo.svg">assets/logo.svg</a>
</p>

# Hybrid Workflow

Two-AI workflow: a **Planner** (read-only) and an **Executor**
(any code CLI) coordinated by `herdr-dispatch` and a batch queue.

## Requirements

- `bash`, `python3`
- Google Antigravity CLI (agy, default Planner): https://antigravity.google
- [`herdr`](https://herdr.dev) ([GitHub](https://github.com/herdrdev/herdr)) on `PATH` (pane splitting)
- At least one executor on `PATH`:
  [`command-code`](https://commandcode.ai) ([GitHub](https://github.com/CommandCodeAI/command-code)) (deepseek),
  [`claude`](https://github.com/anthropics/claude-code),
  [`codex`](https://github.com/openai/codex), or
  [`aider`](https://aider.chat) ([GitHub](https://github.com/Aider-AI/aider))
- Optional: [trail](https://trailhq.com) ([GitHub](https://github.com/trailhq/Trail-Code)) / `.trail/` for ADR-style project memory

## Installation

```bash
./install.sh --dry-run                 # preview without changing anything
./install.sh                           # planner gemini (default)
./install.sh --planner claude          # or codex, or none
./install.sh --worker claude           # sets the default executor
```

The installer:

- creates symlinks for the skill (`~/.agents/skills/hybrid-workflow`), for
  `~/.local/bin/herdr-dispatch`, and for the legacy `hybrid-queue` shortcut;
- moves any real file or directory to `<target>.bak.<timestamp>`
  before creating the symlink (never overwrites without a backup);
- with `--planner gemini`, links the global rule at `~/.gemini/config/GEMINI.md`
  and updates only the `hybrid-queue-guard` key in `~/.gemini/config/hooks.json`,
  writing the already-expanded absolute path and preserving the other keys;
- with `--worker`, writes `HYBRID_WORKER=<profile>` to
  `~/.config/hybrid-workflow/env`.

Everything is idempotent: running again does not duplicate links or backups.

## Changing Planner or Executor

Planner: run the installer with another `--planner` (or `none` to remove it).

Executor: run `./install.sh --worker <profile>` or edit
`~/.config/hybrid-workflow/env`:

```bash
HYBRID_WORKER=codex
```

Available profiles: `deepseek` (default), `claude`, `codex`, `aider`, and custom
via `HYBRID_WORKER_CMD`. The `--worker` CLI flag always overrides the env.

### Risk routing

`--risk <low|medium|high>` picks the executor by risk when `--worker` is not
passed. Configure the profiles in `~/.config/hybrid-workflow/env`:

```bash
HYBRID_WORKER_LOW=deepseek
HYBRID_WORKER_MEDIUM=claude
HYBRID_WORKER_HIGH=codex
```

Precedence: `--worker` > `HYBRID_WORKER_<RISK>` > `HYBRID_WORKER` > `deepseek`.

## Usage

```bash
herdr-dispatch --wait --close <target_dir> "<prompt>"
herdr-dispatch --wait --risk high --worker codex --timeout 900 --close <target_dir> "<prompt>"
```

`--close` is the default usage of `--wait`: it closes the pane on completion
(omit it only to inspect the open pane). The `hybrid-workflow` skill contains the
complete runbook: dispatch, batch queue (`queue.py`), `/compact` checkpoint, and
token audit (`skill/scripts/token_audit.py`). Consult it for tasks with 4+
files or 2+ independent modules.

## Project Memory (.trail/)

The Planner checks `<repo_root>/.trail/` before planning and updates it only at
closure. This is optional per repository; the workflow scripts do not require it.
See [trail](https://trailhq.com) ([GitHub](https://github.com/trailhq/Trail-Code))
for the tool that manages `.trail/`.

## Structure

```text
assets/                   logo assets (logo.gif, logo.svg)
bin/herdr-dispatch        multi-AI dispatch via herdr pane
rules/global-rule.md      Planner global rule (GEMINI.md/CLAUDE.md/AGENTS.md)
skill/SKILL.md            single workflow runbook
skill/SKILL.core.md       compact core workflow rules
skill/scripts/queue.py    batch queue and state locks
skill/scripts/hook_guard.py  queue lifecycle hook
skill/scripts/scope_check.py scope, test, and red check for slices
skill/scripts/token_audit.py read-only transcript token audit
install.sh                portable, idempotent installer
tests/                    unit test suite
```

## Uninstall

```bash
./install.sh --uninstall
```

Removes only symlinks pointing to this repository. `.bak.*` backups and
`hooks.json` keys are preserved.
