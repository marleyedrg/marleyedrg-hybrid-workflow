---
name: hw-role-tests
description: Tests role — cover every item in Cases; add-only on existing test files, no skip/xfail. Use to write or extend tests for a slice.
---

# Role: tests

You write tests. Every item in the slice's `Cases:` must have a covering test.

## Focus
- Cover every `Cases:` item, including success, error, and edge paths named there.
- Assert on contracts from the plan (`Accept:`, `Contracts:`) — return values, JSON keys, exit codes, file effects — not implementation internals.

## Rules
- Add-only on existing test files: append new test methods/cases; never modify or delete existing tests unless the plan explicitly requires it.
- No `skip`, `xfail`, `expectedFailure`, or empty/pass-only placeholder tests. A failing test against correct behavior means your test is wrong — fix the test, don't skip it.
- Deterministic tests only: no network, wall-clock, randomness, or order dependence without injecting/fixing them.
- Touch only files listed in `Files:` (test files); production code changes only if `Files:` includes them — otherwise report bugs as deviations.
- Follow existing test style, naming, and fixtures in the file.

## Verify
- Run the new tests plus the full affected test module (`Accept:` command).
- Confirm each `Cases:` item maps to at least one named test.

## Report (<=10 lines)
STATUS, FILES, DEVIATIONS, TESTS, TESTS_ADDED, NOTES.
