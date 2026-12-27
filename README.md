<p align="center">
  <img src="assets/logo.gif" width="180" alt="Hybrid Workflow logo">
</p>

<p align="center">
  Static SVG: <a href="assets/logo.svg">assets/logo.svg</a>
</p>

# Hybrid Workflow

When one AI both designs the house *and* lays the bricks, its head fills up with sawdust. After a few file dumps, diffs, and retries, it forgets the blueprint, edits the wrong wall, and burns your best model's quota on boilerplate.

**Hybrid Workflow** splits the job in two, like an architect and a builder sharing a desk:

- **Planner (read-only):** reads the repo, maps the problem, writes a tight plan, and inspects the result. It never writes code, never runs mutating commands, and never grades its own homework.
- **Executor (any code CLI):** lives in its own terminal pane, gets handed one focused slice at a time, writes the code and tests, commits when green, and closes its pane on the way out.

Because the Planner didn't write the code, it checks the diff without ego. And because the Executor only sees the slice it owns, it stays fast and focused.

---

## How each piece fits together

Think of the repo as a small workshop. Every tool has one obvious job:

| Piece | Workshop analogy | What it actually does |
| --- | --- | --- |
| `bin/herdr-dispatch` | **Pneumatic tube** | Opens a fresh terminal pane via `herdr`, hands the Executor a lean prompt (plan path + slice + one non-obvious constraint), waits for it to finish, and closes the pane (`--close`). v2: `--role`/`--name`/`--done-file` for role-based, non-blocking parallel dispatch. |
| `skill/scripts/roles.py` (+ `skill/roles/`) | **Casting board** | The v2 Role Registry: built-in roles (`default`, `backend`, `ui`, `tests`, `refactor`, `reviewer`) pin worker/model/effort plus a role micro-skill; env and `~/.config/hybrid-workflow/roles/` override them. |
| `skill/scripts/worktree.py` | **Isolated workbenches** | Creates per-slice git worktrees (`hw/<id>` branches) outside the repo, reports status, and cherry-pick-integrates finished slices back to `main` (auto-abort on conflict). |
| `skill/scripts/dispatch_wave.py` | **Wave conductor** | The v2 parallel orchestrator: picks a conflict-free wave via `queue.py ready`, gives each slice its own worktree + pane, and watches them all with a per-pane watchdog. |
| `rules/global-rule.md` | **House rules on the wall** | Keeps the Planner read-only and sets the ground rules for `GEMINI.md`, `CLAUDE.md`, or `AGENTS.md`. |
| `skill/SKILL.core.md` | **Pocket cheat sheet** | The compact rules the Planner loads by default so it doesn't waste context before the work even starts. |
| `skill/SKILL.md` | **Full shop manual** | The complete runbook for bigger jobs (4+ files or 2+ modules), loaded only when needed. |
| `skill/scripts/queue.py` | **Clipboard & checklist** | Tracks multi-slice jobs (`t1..tN`): clean baseline SHA, attempts (max 2 before replan), recorded contracts, and done/failed state in `<scratch>/hybrid-queue.json`. |
| `skill/scripts/scope_check.py` | **Building inspector** | Verifies the Executor only touched files on the work order, didn't skip or delete existing tests, and actually saw the new test fail first (`--red` on `medium`/`high` risk). |
| `skill/scripts/hook_guard.py` | **Safety latch** | Keeps the queue lifecycle honest by injecting current state into the Planner's context so slices don't drift or jump ahead. |
| `skill/scripts/token_audit.py` | **Utility meter** | Reads session transcripts (read-only) to show where your tokens went, phase by phase. |
| `.trail/` *(optional)* | **Ship's logbook** | ADR-style project memory of past decisions and dead ends. Read before planning, updated only at closure. |

> **About the `hybrid-queue` name:** You might still spot `hybrid-queue` inside internal names like `hybrid-queue.json` (runtime state file) and `hybrid-queue-guard` (hook key in `hooks.json`). Those are **active**, not dead code. What *is* retired is the old `~/.agents/skills/hybrid-queue` symlink — `install.sh` actively removes it and verifies it's gone.

---

## Two ways to run a task

Not every job needs a full blueprint. You don't call a structural engineer to hang a picture frame.

1. **`ef` (Executor-first) — the quick path**
   Used automatically for small, obvious `low`-risk changes (1–3 files, single module: copy/i18n/CSS tweaks, renames, config values, or files you named directly). Skips the planning ceremony and sends the task straight to the Executor. One guided retry if it slips; after that, it comes back to you.

2. **`normal` (Planner-first) — the full bench**
   Used for `medium`/`high` risk, bug fixes or logic changes, ambiguous requests, or anything spanning 4+ files / 2+ modules (or anytime you type `normal`, `no-ef`, or `/plan`). The Planner breaks the work into small slices, queues them with `queue.py`, inspects each one with `scope_check.py`, and asks you to `/compact` between chunks so the drafting table stays clear.

### v2: roles & parallel waves

v2 adds a **Role Registry** (`roles.py`) and **parallel waves**. A slice can declare `**Role:** backend|ui|tests|refactor|reviewer` to pin its Executor's worker/model/effort and inject a role micro-skill (`herdr-dispatch --role <role>`), and independent slices can run **side by side** — each in its own git worktree (`worktree.py`, branch `hw/<id>`) and its own pane.

```bash
# pick a conflict-free wave (deps done, no shared files/contracts)
python3 skill/scripts/queue.py --state "$STATE" ready --max 3 --json

# dispatch the whole wave in parallel (per-pane watchdog aborts only a stalled pane)
python3 skill/scripts/dispatch_wave.py --state "$STATE" --repo . --plan "$PLAN" --auto --max 3

# integrate one slice back to main (cherry-pick; aborts cleanly on conflict)
python3 skill/scripts/worktree.py integrate --repo . --id t1
```

Then re-run the slice's `Accept` on `main` before `queue.py done` — a green worktree does not prove the integrated tree is green. Note that worktrees only contain tracked files: gitignored files (`.env`, `node_modules`, `.venv`) must be symlinked or installed inside the worktree first. And some slices should **never** run in parallel: anything sharing a database or fixed ports, migrations, lockfile changes, or a tight shared API rate-limit stays serial.

---

## Risk routing

You wouldn't pay a master carpenter to tighten a loose screw, and you wouldn't hand an apprentice a load-bearing beam.

`--risk <low|medium|high>` lets you route each slice to the right Executor automatically when `--worker` isn't passed. Configure your tiers in `~/.config/hybrid-workflow/env`:

```bash
HYBRID_WORKER_LOW=deepseek
HYBRID_WORKER_MEDIUM=claude
HYBRID_WORKER_HIGH=codex
```

Precedence: `--worker` flag → `HYBRID_WORKER_<RISK>` → `HYBRID_WORKER` → `deepseek`.

---

## Requirements

- `bash`, `python3`
- Google Antigravity CLI (`agy`, default Planner): https://antigravity.google
- [`herdr`](https://herdr.dev) ([GitHub](https://github.com/herdrdev/herdr)) on `PATH` (pane splitting)
- At least one Executor on `PATH`:
  [`command-code`](https://commandcode.ai) ([GitHub](https://github.com/CommandCodeAI/command-code)) (`deepseek`),
  [`claude`](https://github.com/anthropics/claude-code),
  [`codex`](https://github.com/openai/codex), or
  [`aider`](https://aider.chat) ([GitHub](https://github.com/Aider-AI/aider))
- Optional: [trail](https://trailhq.com) ([GitHub](https://github.com/trailhq/Trail-Code)) for `.trail/` project memory

## Installation

```bash
./install.sh --dry-run                 # preview without touching anything
./install.sh                           # planner gemini (default)
./install.sh --planner claude          # or codex, or none
./install.sh --worker claude           # set the default executor
```

What `install.sh` actually does:

- symlinks the skill (`~/.agents/skills/hybrid-workflow`) and `~/.local/bin/herdr-dispatch`;
- removes the retired `~/.agents/skills/hybrid-queue` symlink if it's still hanging around;
- backs up any real file or directory to `<target>.bak.<timestamp>` before replacing it;
- with `--planner gemini`, links the global rule at `~/.gemini/config/GEMINI.md` and updates only the `hybrid-queue-guard` key in `~/.gemini/config/hooks.json` (preserving every other key);
- with `--worker`, writes `HYBRID_WORKER=<profile>` to `~/.config/hybrid-workflow/env`.

Running it again is safe and idempotent: no duplicate links, no duplicate backups.

## Switching Planner or Executor

Run `./install.sh --planner <gemini|claude|codex|none>` to swap the Planner, or `./install.sh --worker <profile>` (or edit `~/.config/hybrid-workflow/env`) to change the default Executor.

Available profiles: `deepseek` (default), `claude`, `codex`, `aider`, or anything custom via `HYBRID_WORKER_CMD`. Passing `--worker` on the command line always wins over the env file.

### Worker / Configuration defaults (`command-code`)

For the Command Code (`command-code`) provider via the default `deepseek` worker profile, the Executor model/effort defaults depend on `--mode`:

| Mode | Model | Effort |
| --- | --- | --- |
| `--mode ef` (Executor-First) | `meta/muse-ember-1.1` | `--effort low` |
| `--mode normal` (default / `no-ef`) | `deepseek/deepseek-v4.1-flash` | `--effort off` |

To change these defaults in the repository:

- `bin/herdr-dispatch` — default model/effort resolution for `--mode ef` and `--mode normal`.
- `rules/global-rule.md`, `skill/SKILL.core.md`, `skill/SKILL.md` — Planner dispatch instructions.

To override locally without editing the repo, set these in `~/.config/hybrid-workflow/env`:

```bash
HYBRID_EF_MODEL=meta/muse-ember-1.1
HYBRID_EF_EFFORT=low
HYBRID_NORMAL_MODEL=deepseek/deepseek-v4.1-flash
HYBRID_NORMAL_EFFORT=off
```

## Usage

```bash
# Quick low-risk slice (closes the pane automatically when done)
herdr-dispatch --wait --close <target_dir> "<prompt>"

# Heavy slice pinned to a stronger worker with a longer timeout
herdr-dispatch --wait --risk high --worker codex --timeout 900 --close <target_dir> "<prompt>"

# v2: role-based, non-blocking dispatch (used by dispatch_wave.py in parallel waves)
herdr-dispatch --role backend --name t1-backend --done-file /tmp/t1.done <target_dir> "<prompt>"

# v2: inspect/override the Role Registry, and run a manual parallel slice's lifecycle
python3 skill/scripts/roles.py list --json
python3 skill/scripts/roles.py resolve backend --mode normal --json
python3 skill/scripts/worktree.py create --repo . --id t1 --baseline <sha>
python3 skill/scripts/worktree.py integrate --repo . --id t1   # then re-run Accept on main
python3 skill/scripts/worktree.py cleanup --repo . --id t1 --delete-branch
```

Leave off `--close` only when you want to keep the Executor's pane open to poke around.

### Watchdog (on by default with `--wait`)

The watchdog polls the Executor's pane every ~15s (`HYBRID_WATCHDOG_INTERVAL`) so a stuck Executor doesn't burn the whole `--timeout`. Opt out with `--no-watchdog` (`--watchdog` is accepted for compatibility); tune the stall threshold with `HYBRID_WATCHDOG_STALL` (default 90s). On a repetitive error loop (same error ≥2× in the pane snapshot) or a stall (pane unchanged >90s, when not actively rendering), it prints `[watchdog] <reason>` plus the last 30 pane lines, sends `C-c`, closes the pane, and exits `125` — the Planner regains control immediately instead of waiting for the timeout.

Relatedly, the Executor is **fail-fast**: on a non-trivial build/test/render error (or after one quick check still failing) it stops immediately — no looping or guessing workarounds — and hands back to the Planner the exact error, the failing command, and its diagnosis.

## Project layout

```text
assets/                      logo assets (logo.gif, logo.svg)
bin/herdr-dispatch           multi-AI dispatch via herdr pane
rules/global-rule.md         Planner global rule (GEMINI.md/CLAUDE.md/AGENTS.md)
skill/SKILL.core.md          compact rules loaded by default
skill/SKILL.md               full workflow runbook (on demand)
skill/scripts/queue.py       batch queue, slice state locks, ready-wave selection
skill/scripts/roles.py       v2 Role Registry (worker/model/effort/skill per role)
skill/scripts/worktree.py    v2 isolated per-slice git worktree manager
skill/scripts/dispatch_wave.py v2 parallel wave orchestrator (per-pane watchdog)
skill/roles/                 v2 role micro-skills (backend/ui/tests/refactor/reviewer)
skill/scripts/hook_guard.py  queue lifecycle hook
skill/scripts/scope_check.py scope, test-integrity, and --red checks
skill/scripts/token_audit.py read-only transcript token audit
install.sh                   portable, idempotent installer
tests/                       unit test suite
```

## Uninstall

```bash
./install.sh --uninstall
```

Removes only symlinks pointing to this repository. `.bak.*` backups and `hooks.json` keys are left untouched.
