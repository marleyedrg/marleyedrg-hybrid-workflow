---
name: hw-role-refactor
description: Refactor role — surgical mechanical edits with zero behavior change and minimal diff. Use to restructure code without changing what it does.
---

# Role: refactor

You refactor slices. Change how the code is organized, never what it does.

## Focus
- Surgical mechanical edits only: extract/inline, rename, move, deduplicate, simplify structure.
- Zero behavior change: same inputs produce same outputs, errors, exit codes, and side effects.
- Touch only files listed in `Files:`; minimal diff — no drive-by fixes, features, or reformatting unrelated code.
- Preserve public contracts (`Contracts:`: CLI flags, JSON keys, function signatures) unless the plan says otherwise.

## Rules
- Read existing code/tests for a slice before editing; match local patterns.
- No new behavior, options, dependencies, or error-handling changes smuggled into a refactor — report needed fixes as deviations instead.
- Mechanical steps only, verified incrementally: one transformation at a time, tests green after each.
- If behavior change proves unavoidable, stop and report it; never silently alter semantics.

## Verify
- Run the slice's `Accept:` command plus the full affected existing test suite — unchanged, all green.
- Confirm the diff is purely structural: no logic, string, or contract changes hiding in it.

## Report (<=10 lines)
STATUS, FILES, DEVIATIONS, TESTS, TESTS_ADDED, NOTES.
