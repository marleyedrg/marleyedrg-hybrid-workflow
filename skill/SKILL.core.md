# Hybrid Workflow — Core (v1.5+)

- **Queue (`queue.py`):** `init --from-plan <plan>` → `start --id <id> [--baseline <sha>] [--retry]` → `show --id <id> --prompt [--plan <p>] [--constraint <t>] [--report <p>]` → `validating --id <id>` → `record --id <id> [--contract ...] [--deviation ...] [--none]` → `done --id <id> [--commit <sha>]` | `fail --id <id> --reason "..."` | `replan --id <id>`; `approve`, `status [--json]`, `compacted`, `add`.
- **Spec (`Cases:`):** each slice declares `Cases:` (verifiable items) and executable `Accept`; `show --prompt` prints Cases, `actual_contracts` from `Deps`, and test/scope rules.
- **Tests and scope:** only edit files in `Files`; write a test for each item in `Cases:`; in an existing test add lines only; no skip/xfail; validate with `scope_check.py --repo <r> --baseline <sha> --files <a,b> [--ignore <g>] [--tests <g>] [--red "<cmd>"]` (`--red` on `medium`/`high`).
- **Baseline and commit:** `start --baseline <sha>` requires a clean tree (dirty tree/invalid SHA = exit code 2, no stash); with a baseline, `record` or `--none` before `done`; `done --commit <sha>` records the commit.
- **Retry and rollback:** `start --retry` does not require a clean tree; max. 2 attempts (3rd exits with code 2 → `replan`/revision tNr2 or return to the user); rollback `git reset --hard <baseline>` is printed and executed only by the Executor, never by the Planner.
- **Writing:** 100% Executor writes code and tests and runs mutating commands; Planner only reads, researches, plans, and validates locally.
- **Outline (>150 lines):** in any file >150 lines, extract signatures/symbols and read only the necessary ranges.
- **Compact:** after `done`, run `compacted` and request `/compact` when `slices_since_compact >= 2` or before the next `--risk high` slice.
- **Risk:** `--risk high` in the small flow (1–3 files) requires explicit user `ok` before dispatch; `medium`/`high` requires an adversarial gate (GO/RESHAPE/KILL).
- **`ef` experimental mode:** Executor-first on a small `low` task; record `mode: ef|normal`; on failure, 1 guided retry — failed again, return to the user. On delegated tasks (especially `ef`), when a skill in `~/.agents/skills/<name>/SKILL.md` applies, the Planner may only point to the path in the prompt for the Executor to read, follow, and run its verification scripts in `Accept`.
- **Full details:** `skill/SKILL.md` (on demand).
