---
name: hybrid-workflow
description: >-
  Declarative Hybrid Workflow runbook: dispatch via herdr-dispatch, batch queue
  with queue.py, and /compact checkpoint. Use for 4+ files, 2+ independent
  modules, sweeps, refactors, or slice-based features.
---

# Hybrid Workflow

Single source of truth for Planner + Executor (any AI).

> **v1.5+ operational summary:** load `SKILL.core.md` (≤18 lines) by default; this file is the complete reference, consulted on demand.

## 1. Dispatch (`herdr-dispatch --wait --close`)

Syntax: `herdr-dispatch --wait [--no-watchdog] --close [--worker <profile>] [--mode <ef|normal>] [--risk <low|medium|high>] [--timeout <sec>] <target_dir> "<prompt>"`

- `--worker`: `deepseek` (default), `claude`, `codex`, `aider`, or custom (`HYBRID_WORKER_CMD`); user default in `~/.config/hybrid-workflow/env`.
- `--mode <ef|normal>`: Executor mode for the `deepseek`/`command-code` profile; `ef` → model `meta/muse-ember-1.1`, effort `low`; `normal` (default) → model `deepseek/deepseek-v4.1-flash`, effort `off`. Env overrides: `HYBRID_EF_MODEL` / `HYBRID_EF_EFFORT` and `HYBRID_NORMAL_MODEL` / `HYBRID_NORMAL_EFFORT` (empty effort omits `--effort`).
- `--risk <low|medium|high>`: picks the worker via `HYBRID_WORKER_LOW/MEDIUM/HIGH` when `--worker` is not passed (precedence: `--worker` > `HYBRID_WORKER_<RISK>` > `HYBRID_WORKER` > `deepseek`).
- `--timeout <sec>`: wait cap (default 300s); only on heavy slices.
- `--watchdog` / `--no-watchdog`: watchdog is **ON by default** with `--wait` (`--watchdog` kept accepted for backwards compatibility; opt out with `--no-watchdog`): poll `herdr pane read <pane> --source recent --lines 40` every ~15s (`HYBRID_WATCHDOG_INTERVAL`), aborting the wait with exit `125`, printing `[watchdog] <reason>` plus the last 30 pane lines, on a repetitive error loop (same error/failure pattern ≥2× in the snapshot) or a critical stall (pane unchanged >90s, `HYBRID_WATCHDOG_STALL`, when not actively rendering frames — changing output resets the timer); the Planner immediately regains control instead of waiting for `--timeout`.
- `--close`: mandatory by default to close the pane on completion (omit only if you need to inspect the open pane).
- Ultra-lean prompt: plan path + section/slice + 1 non-obvious constraint; never repeat what is already in the plan.
- `--risk high` in the small flow (1–3 files) requires explicit user `ok` before dispatching.
- Before finishing: review `git diff` and run the acceptance criteria locally; failure = max. 2 attempts (`queue.py start --retry`), then `replan` (revision tNr2) or return to the user.
- `Accept` = executable command; minimal output on success and complete output on failure.
- **Script validation:** `scope_check.py` (scope, test integrity, skip/xfail, and `--red` on `medium`/`high`); on `medium`/`high`, mandatory adversarial gate (`GO`/`RESHAPE`/`KILL`).
- **Non-git / skill / config targets:** when editing files outside a Git repo (e.g. `~/.agents/skills/<name>`, `~/.gemini/config`), pass a scratch directory as `<target_dir>` and reference target files by absolute path in the prompt so `command-code` does not leave `.commandcode/` inside skill/config folders; validate cleanliness with `ls -la <dir>` and, when updating from user-pasted full content, run a deterministic `diff -u` instead of eyeballing.
- **Outline (>150 lines):** for any file >150 lines, extract signatures/symbols and read only the necessary ranges.
- **100% Executor writes/mutates:** all writing (code and tests) and mutating commands (including rollback `git reset --hard <baseline>`) belong to the Executor, never the Planner. Baseline rollback is printed by `queue.py` and executed only by the Executor on the working branch.
- **Executor fail-fast (hand-back on error):** on a non-trivial build/test/render error (or after 1 quick check still fails), the Executor MUST stop immediately — no looping or guessing workarounds — and return to the Planner the exact error message, failing command, and diagnosis.
- **Commits:** no automatic attribution trailers; preserve Git `user.name`/`user.email`.
- **`ef` auto mode:** Executor-first is the automatic default for small `low`-risk tasks (section 5).

## 2. Batch Queue (`scripts/queue.py`)

- **Trigger:** 4+ files or 2+ independent modules.
- **Single plan outside the repo, immutable:** `## Slice t1..tN`, `## Critical Invariants`; single state in `<scratch>/hybrid-queue.json` (injected by `hook_guard.py`) — never `## Queue State` in Markdown, zero `edit_file` on the plan between slices.
- **Compact Spec-First template (compatible with `queue.py init --from-plan`)** — concentrate tokens on signatures, types, invariants, edge cases, and `Cases:` (no duplicated final acceptance section):
  ```markdown
  ### Slice t1 — <short title>
  - **Risk:** `low` | **Files:** `a.py, b.py` | **Deps:** `-` | **Contracts:** `-`
  - **Accept:** `pytest tests/test_a.py -q`
  - **Cases:** case 1; case 2 (verifiable items, one per line or list)
  - **Spec:** exact signatures, types, edge rules (zero redundant prose).
  ```
- **Flow (v1.5+):** `init --from-plan <plan.md>` (single call; validates IDs/risk/files/Accept and the 3-file-per-slice cap) `→ start --id <id> [--baseline <sha>] [--retry] → show --id <id> --prompt [--plan <p>] [--constraint <t>] [--report <p>] → validating --id <id> → record --id <id> [--contract ...] [--deviation ...] [--none] → done --id <id> [--commit <sha>] | fail --id <id> --reason "..."`; `approve` for `--risk high`, `replan --id <id>`, `status [--json]`, `compacted`; `add` only for manual adjustments. `prompt` remains a backwards-compatible alias for `show --prompt`.
- **`show --prompt`:** prints the slice block (with `Cases:`), `actual_contracts` from `Deps`, and scope/test rules: may read other files; only edits those in `Files`; tests for each item in `Cases:`; in an existing test add lines only; no skip/xfail; run `Accept`; finish with a `REPORT` ≤10 lines (`STATUS`, `FILES`, `DEVIATIONS`, `TESTS`, `TESTS_ADDED`, `NOTES`).
- **Baseline:** `start --baseline <sha>` requires a clean tree (`git status --porcelain`); a dirty tree or invalid SHA exits with code 2 (no automatic stash). A slice with a baseline requires `record` or `--none` before `done`; `done --commit <sha>` records the commit. `fail`/`start --retry` print `rollback (Executor): git reset --hard <baseline> (working branch only)` without executing git; the Executor applies it.
- **Retry:** `start --retry` does not require a clean tree or `queued` status if a baseline/attempt already exists; increments `attempts`; on the 3rd attempt exits with code 2 (`max 2 attempts reached: replan slice (revision tNr2) or return to the user`).
- **Scope check:** `scope_check.py --repo <path> --baseline <sha> --files <a,b,c> [--ignore <glob,...>] [--tests <glob,...>] [--red "<command>"] [--json]` — code 0 if it passes, 2 if it fails; checks `out_of_scope`, `weakened_test`, `skip_added`, and `red_check` (test must fail on the baseline; temporary worktree is always removed; user tree untouched). `--red` required on `medium`/`high`.
- **March:** `serial` (default) or `worktree`/`parallel` (cap of 3 simultaneous, only items with no shared files/contracts).
- **`--risk` (when in doubt, go up one level):** `high` = auth/permissions, money/billing, database schema/migration, secrets/security, irreversible deletion, or infra/install scripts; `medium` = core business logic, API contracts, concurrency/shared state, or refactor with multiple callers; `low` = docs, isolated tests, simple UI/style, or new files with no side effects.
- **Validation gate:** `low` = diff + local checks; `medium`/`high` = adversarial review (plan x git diff) with `file:line` evidence and verdict `GO` (`done`), `RESHAPE` (`fail`), or `KILL` (replan).

## 3. Checkpoint 0 and `/compact`

- **Checkpoint 0 (conditional on queue plan, 4+ files):** when delivering the plan, require approval via **`/compact approved`** before `t1` **only when planning was heavy** (>10k–12k tokens or multiple code/skill reads) — it discards from the window the `/plan` prompt, exploratory reads, and the `write_file` payload (the plan stays saved on disk for `t1..tN`). For light plans, approve directly without `/compact` to avoid wasting summarization output.
- **Between slices:** when closing `tN`, validate locally, record via `queue.py validating`/`record`/`done`, and end the turn asking for `/compact` before `tN+1` (without editing the plan). Run `queue.py compacted` after compaction when `slices_since_compact >= 2` or before the next `--risk high` slice.
- On resume, read only: `queue.py status` + `## Slice tN+1` (state is also injected by `hook_guard.py`).
- Never re-read files/diffs from `done` slices.
- Validation with minimal output on success (e.g., `git diff --stat`, `pytest -q`) and full error output on failure; use a light subagent only to locate files, keeping direct reading of critical code in the Planner.

## 4. Script Contract and Quick Commands

- **Do not read the source code of `queue.py`, `scope_check.py`, `token_audit.py`, or `herdr-dispatch`; use the commands below.**
- `token_audit.py [<transcript_full.jsonl>]`: output = actual Planner tokens, breakdown by category, top 10 direct and top 5 accumulated; `--by-phase` adds weighted cost by phase (default weights `1/0.1/5` are placeholders — replace with provider prices) and extra indicators. With no argument, uses the most recent transcript.
- `scope_check.py`: validates scope/tests/red after the slice; never touches the user's tree (uses a temporary git worktree in `--red`).

```bash
SKILL_DIR="$HOME/.agents/skills/hybrid-workflow"
STATE="<scratch>/hybrid-queue.json"
PLAN="<plan>.md"

python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" init --max-worktrees 3 --from-plan "$PLAN"
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" start --id t1 --mode serial [--baseline <sha>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" start --id t1 --retry [--baseline <sha>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" show --id t1 --prompt [--plan "$PLAN"] [--constraint "..."] [--report <path>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" validating --id t1
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" record --id t1 [--contract "..."] [--deviation "..."] [--none]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" done --id t1 [--commit <sha>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" fail --id t1 --reason "..."
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" replan --id t1
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" status [--json]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" compacted
python3 "$SKILL_DIR/scripts/scope_check.py" --repo <path> --baseline <sha> --files <a,b> [--ignore <glob>] [--tests <glob>] [--red "<cmd>"]
python3 "$SKILL_DIR/scripts/token_audit.py" [<transcript_full.jsonl>] [--by-phase]
```

## 5. Automatic `ef` Mode (Executor-First) and `no-ef` Opt-Out

- **Default:** `ef` is the automatic default for small `low`-risk tasks, so the user does not need to type `ef` in daily use. `normal` (Planner-first) remains mandatory whenever any rule below forces it.
- **Auto-`ef` applies automatically ONLY when ALL are true:**
  1. **Small, obvious scope:** 1–3 files, single module, no public interface/contract, schema, migration, lockfile, or global config change — clearly bounded from the prompt itself (no guessing hidden coupling).
  2. **Strictly bounded `low`-risk category:** visual/UI/CSS/layout/copy/i18n tweaks (colors, alignment, spacing, text, removing styles — automated `Accept` covers build/lint, visual acceptance remains manual); mechanical edits (renames, import cleanup, doc/README updates, small config value tweaks); or tasks where the user explicitly names the target file(s) and exact change.
  3. **Clear intent:** no design ambiguity that requires the Planner to read code before deciding what to change.
- **Always stays `normal` (Planner-first) when ANY is true:** any bug fix or logic/behavior change (unless the user explicitly types `ef`); risk is `medium` or `high` (auth, security, DB/schema, concurrency, public API/contract changes); large flow (4+ files or 2+ independent modules); ambiguous request where reading code is required to formulate the spec or ask clarifying questions; or the user explicitly asks for `normal`, `no-ef`, or `/plan`.
- **Record:** note `mode: ef` or `mode: normal` at closure (report/`.trail/`) for auditability.
- **`ef` flow:** the Planner gives the Executor only the short objective + allowed files + verifiable `Accept` (pointing to `~/.agents/skills/<name>/SKILL.md` when a skill applies); the Executor explores and implements first; the Planner still defines `Cases:` + executable `Accept`, verifies a clean baseline, dispatches to the Executor with `--mode ef`, and validates afterward (`git diff`, `Accept`, `scope_check.py` for scope/tests).
- **`normal` dispatches:** use `--mode normal` (default, `deepseek/deepseek-v4.1-flash`, `effort=off`), whether implicit or chosen via `normal`/`no-ef` opt-out.
- **Failure:** if validation fails, the Planner reads the relevant code and runs 1 guided retry (concrete error + minimal fix). If it fails again, roll back and return to the user — do not insist or switch to normal mode mid-task.
- **Gate waiver and revert:** promoting `ef` to automatic for these narrow categories waives the 5–10 task Phase 2 A/B gate; keep logging `mode: ef|normal` and revert `ef` to manual opt-in if retry/rework rate exceeds ~20–30%.
- **`normal` mode:** Planner plans in detail (contracts/cases) and the Executor simply executes the plan.
- **Skill delegation (`~/.agents/skills/<name>/SKILL.md`):** on a delegated task (especially `ef`), when a skill available at `~/.agents/skills/<name>/SKILL.md` applies, the Planner does not need to read it: just point to the path in the dispatch prompt and require the Executor to read it, follow the skill, and run its verification scripts in `Accept`. Example:
  ```text
  Objective: <short>. Files: <a, b>. Skill: read and follow ~/.agents/skills/<name>/SKILL.md.
  Accept: <skill verification script> && <project check>
  ```

## 6. Phase 2 A/B Protocol and Decision Gates

- **Objective:** compare `mode: ef` vs `mode: normal` on small `low` tasks (same type/size) to decide whether `ef` becomes the default.
- **Collection:** for each task, record `mode`, first-attempt success, number of retries, `actual tokens` (`token_audit.py`), green `Accept`/`scope_check.py`, and number of returns to the user; at least 5 tasks per arm before deciding.
- **Gate 1 — Safety:** `ef` is eligible only if no `ef` task fails `Accept`, scope, or test integrity on the Planner's 1st validation.
- **Gate 2 — Efficiency:** `ef` is promoted to default if first-attempt success ≥ `normal` and total cost (tokens + retries) is lower; a tie keeps `ef` experimental.
- **Gate 3 — Rework:** if `ef` requires more than 1 retry or more returns to the user than `normal`, keep it experimental; if it worsens in 2 consecutive measurements, discard `ef`.
- **Decision:** promote (`ef` default on `low`), keep experimental (more data), or discard; record the decision and numbers in `.trail/`.
