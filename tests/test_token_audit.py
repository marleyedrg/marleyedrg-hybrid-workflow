import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
AUDIT_PY = REPO_ROOT / "skill" / "scripts" / "token_audit.py"


def make_transcript():
    return [
        {"step_index": 0, "type": "USER_INPUT", "content": "/plan"},
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "content": "planning",
            "input_tokens": 1000,
            "cache_read_tokens": 100,
            "output_tokens": 50,
            "tool_calls": [
                {"name": "read_file", "args": {"Path": "a.py"}},
                {
                    "name": "run_command",
                    "args": {"CommandLine": "which herdr-dispatch"},
                },
                {
                    "name": "write_file",
                    "args": {
                        "Path": "plan.md",
                        "Content": "usar herdr-dispatch e queue.py start",
                    },
                },
            ],
        },
        {"step_index": 2, "type": "GENERIC", "content": "plan read output"},
        {"step_index": 3, "type": "GENERIC", "content": "which path"},
        {"step_index": 4, "type": "GENERIC", "content": "plan written"},
        {
            "step_index": 5,
            "type": "PLANNER_RESPONSE",
            "content": "despachando",
            "input_tokens": 2000,
            "cache_read_tokens": 200,
            "output_tokens": 100,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {"CommandLine": "herdr-dispatch --wait --close /tmp 'Execute Slice t1'"},
                }
            ],
        },
        {"step_index": 6, "type": "GENERIC", "content": "dispatch ok"},
        {
            "step_index": 7,
            "type": "PLANNER_RESPONSE",
            "content": "queue",
            "input_tokens": 500,
            "cache_read_tokens": 50,
            "output_tokens": 20,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {"CommandLine": "python3 queue.py --state s validating --id t1"},
                }
            ],
        },
        {"step_index": 8, "type": "GENERIC", "content": "validating ok"},
        {
            "step_index": 9,
            "type": "PLANNER_RESPONSE",
            "content": "check diff",
            "input_tokens": 800,
            "cache_read_tokens": 80,
            "output_tokens": 30,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {"CommandLine": "git diff --stat && python3 -m unittest discover -s tests -q"},
                }
            ],
        },
        {"step_index": 10, "type": "GENERIC", "content": "diff"},
        {
            "step_index": 11,
            "type": "PLANNER_RESPONSE",
            "content": "write walkthrough",
            "input_tokens": 400,
            "cache_read_tokens": 40,
            "output_tokens": 10,
            "tool_calls": [{"name": "write_file", "args": {"Path": "walkthrough.md"}}],
        },
        {"step_index": 12, "type": "GENERIC", "content": "written"},
    ]


def phase_rows(stdout):
    rows = {}
    in_table = False
    for line in stdout.splitlines():
        if line.startswith("== Breakdown por fase =="):
            in_table = True
            continue
        if in_table and line.startswith("=="):
            break
        if not in_table:
            continue
        parts = line.split()
        if parts and parts[0] in ("pre_plan", "slice", "validation", "other"):
            rows[parts[0]] = {
                "tokens": int(parts[1].replace(",", "")),
                "events": int(parts[2]),
                "cost": float(parts[3].replace(",", "")),
            }
    return rows


class TokenAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.transcript = Path(self.tmp.name) / "transcript.jsonl"
        lines = [json.dumps(ev, ensure_ascii=False) for ev in make_transcript()]
        self.transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def run_audit(self, *args):
        return subprocess.run(
            [sys.executable, str(AUDIT_PY), *args],
            capture_output=True,
            text=True,
        )

    def test_positional_cli_outputs_legacy_and_phase_sections(self):
        result = self.run_audit(str(self.transcript))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Transcript: {self.transcript}", result.stdout)
        self.assertIn("Tokens reais", result.stdout)
        self.assertIn("== Breakdown por categoria ==", result.stdout)
        self.assertIn("== Breakdown por fase ==", result.stdout)
        self.assertIn("== Top 10 eventos (tokens diretos) ==", result.stdout)
        self.assertIn("== Top 5 vilões acumulados", result.stdout)
        self.assertIn("== Recomendações ==", result.stdout)

    def test_phase_classification_counts_and_default_weighted_cost(self):
        result = self.run_audit(str(self.transcript))
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = phase_rows(result.stdout)
        self.assertEqual(set(rows), {"pre_plan", "slice", "validation", "other"})
        self.assertEqual(rows["pre_plan"]["events"], 5)
        self.assertEqual(rows["slice"]["events"], 4)
        self.assertEqual(rows["validation"]["events"], 2)
        self.assertEqual(rows["other"]["events"], 2)
        self.assertAlmostEqual(rows["pre_plan"]["cost"], 1000 + 100 * 0.1 + 50 * 4.0)
        self.assertAlmostEqual(
            rows["slice"]["cost"],
            (2000 + 200 * 0.1 + 100 * 4.0) + (500 + 50 * 0.1 + 20 * 4.0),
        )
        self.assertAlmostEqual(rows["validation"]["cost"], 800 + 80 * 0.1 + 30 * 4.0)
        self.assertAlmostEqual(rows["other"]["cost"], 400 + 40 * 0.1 + 10 * 4.0)
        total_tokens = sum(row["tokens"] for row in rows.values())
        self.assertIn(f"~{total_tokens:,} tokens", result.stdout)

    def test_custom_weights_change_weighted_cost(self):
        result = self.run_audit(
            str(self.transcript),
            "--weight-input", "2",
            "--weight-cache-read", "0.5",
            "--weight-output", "10",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = phase_rows(result.stdout)
        self.assertAlmostEqual(rows["pre_plan"]["cost"], 1000 * 2 + 100 * 0.5 + 50 * 10)
        self.assertAlmostEqual(
            rows["slice"]["cost"],
            (2000 * 2 + 200 * 0.5 + 100 * 10) + (500 * 2 + 50 * 0.5 + 20 * 10),
        )
        self.assertAlmostEqual(
            rows["validation"]["cost"], 800 * 2 + 80 * 0.5 + 30 * 10
        )

    def test_help_lists_weight_options(self):
        result = self.run_audit("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--weight-input", result.stdout)
        self.assertIn("--weight-cache-read", result.stdout)
        self.assertIn("--weight-output", result.stdout)


def make_large_transcript():
    return [
        {"step_index": 0, "type": "USER_INPUT", "content": "/plan"},
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "content": "write plan",
            "input_tokens": 1000,
            "cache_read_tokens": 100,
            "output_tokens": 50,
            "tool_calls": [
                {
                    "name": "write_file",
                    "args": {
                        "Path": "plan.md",
                        "Content": "### Slice t1\n### Slice t2",
                    },
                }
            ],
        },
        {"step_index": 2, "type": "GENERIC", "content": "plan written"},
        {
            "step_index": 3,
            "type": "PLANNER_RESPONSE",
            "content": "init queue",
            "input_tokens": 500,
            "cache_read_tokens": 50,
            "output_tokens": 20,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "python3 queue.py --state s init --from-plan plan.md"
                    },
                }
            ],
        },
        {"step_index": 4, "type": "GENERIC", "content": "init ok"},
        {
            "step_index": 5,
            "type": "PLANNER_RESPONSE",
            "content": "start t1",
            "input_tokens": 2000,
            "cache_read_tokens": 200,
            "output_tokens": 100,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {"CommandLine": "python3 queue.py --state s start --id t1"},
                },
                {"name": "read_file", "args": {"Path": "big.py"}},
            ],
        },
        {"step_index": 6, "type": "GENERIC", "content": "start ok"},
        {
            "step_index": 7,
            "type": "GENERIC",
            "content": "\n".join(f"{i}: line" for i in range(1, 161)),
        },
        {
            "step_index": 8,
            "type": "PLANNER_RESPONSE",
            "content": "full diff",
            "input_tokens": 700,
            "cache_read_tokens": 70,
            "output_tokens": 35,
            "tool_calls": [
                {"name": "run_command", "args": {"CommandLine": "git diff"}}
            ],
        },
        {"step_index": 9, "type": "GENERIC", "content": "diff"},
        {
            "step_index": 10,
            "type": "PLANNER_RESPONSE",
            "content": "validating t1",
            "input_tokens": 600,
            "cache_read_tokens": 60,
            "output_tokens": 30,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "python3 queue.py --state s validating --id t1"
                    },
                }
            ],
        },
        {"step_index": 11, "type": "GENERIC", "content": "validating ok"},
        {
            "step_index": 12,
            "type": "PLANNER_RESPONSE",
            "content": "checks",
            "input_tokens": 800,
            "cache_read_tokens": 80,
            "output_tokens": 40,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "git diff --stat && python3 -m unittest tests/test_a.py -q"
                    },
                },
                {
                    "name": "read_file",
                    "args": {"Path": "other.py", "StartLine": 1, "EndLine": 151},
                },
            ],
        },
        {"step_index": 13, "type": "GENERIC", "content": "checks ok"},
        {"step_index": 14, "type": "GENERIC", "content": "range read"},
        {
            "step_index": 15,
            "type": "PLANNER_RESPONSE",
            "content": "done t1",
            "input_tokens": 400,
            "cache_read_tokens": 40,
            "output_tokens": 20,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {"CommandLine": "python3 queue.py --state s done --id t1"},
                }
            ],
        },
        {"step_index": 16, "type": "GENERIC", "content": "done ok"},
        {
            "step_index": 17,
            "type": "PLANNER_RESPONSE",
            "content": "post",
            "input_tokens": 300,
            "cache_read_tokens": 30,
            "output_tokens": 10,
            "tool_calls": [
                {"name": "write_file", "args": {"Path": "walkthrough.md", "Content": "ok"}}
            ],
        },
        {"step_index": 18, "type": "GENERIC", "content": "walkthrough written"},
        {
            "step_index": 19,
            "type": "PLANNER_RESPONSE",
            "content": "start t2",
            "input_tokens": 250,
            "cache_read_tokens": 25,
            "output_tokens": 12,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {"CommandLine": "python3 queue.py --state s start --id t2"},
                }
            ],
        },
        {"step_index": 20, "type": "GENERIC", "content": "start t2 ok"},
        {
            "step_index": 21,
            "type": "PLANNER_RESPONSE",
            "content": "retry t2",
            "input_tokens": 150,
            "cache_read_tokens": 15,
            "output_tokens": 8,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "python3 queue.py --state s start --id t2 --retry"
                    },
                }
            ],
        },
        {"step_index": 22, "type": "GENERIC", "content": "retry ok"},
        {
            "step_index": 23,
            "type": "PLANNER_RESPONSE",
            "content": "validating t2",
            "input_tokens": 120,
            "cache_read_tokens": 12,
            "output_tokens": 6,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "python3 queue.py --state s validating --id t2"
                    },
                }
            ],
        },
        {"step_index": 24, "type": "GENERIC", "content": "val t2 ok"},
        {
            "step_index": 25,
            "type": "PLANNER_RESPONSE",
            "content": "done t2",
            "input_tokens": 110,
            "cache_read_tokens": 11,
            "output_tokens": 5,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {"CommandLine": "python3 queue.py --state s done --id t2"},
                }
            ],
        },
        {"step_index": 26, "type": "GENERIC", "content": "done t2 ok"},
    ]


def make_small_transcript():
    return [
        {"step_index": 0, "type": "USER_INPUT", "content": "/plan"},
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "content": "write plan",
            "input_tokens": 1000,
            "cache_read_tokens": 100,
            "output_tokens": 50,
            "tool_calls": [
                {
                    "name": "write_file",
                    "args": {"Path": "plan.md", "Content": "### Slice t1"},
                }
            ],
        },
        {"step_index": 2, "type": "GENERIC", "content": "plan written"},
        {
            "step_index": 3,
            "type": "PLANNER_RESPONSE",
            "content": "dispatch",
            "input_tokens": 2000,
            "cache_read_tokens": 200,
            "output_tokens": 100,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "herdr-dispatch --wait --close /tmp 'Execute Slice t1'"
                    },
                }
            ],
        },
        {"step_index": 4, "type": "GENERIC", "content": "dispatch ok"},
        {
            "step_index": 5,
            "type": "PLANNER_RESPONSE",
            "content": "checks",
            "input_tokens": 700,
            "cache_read_tokens": 70,
            "output_tokens": 35,
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "git diff --stat && python3 -m unittest tests/test_a.py -q"
                    },
                }
            ],
        },
        {"step_index": 6, "type": "GENERIC", "content": "checks ok"},
    ]


def by_phase_rows(stdout):
    rows = []
    in_table = False
    for line in stdout.splitlines():
        if line.startswith("== Breakdown por fase x categoria =="):
            in_table = True
            continue
        if in_table and line.startswith("Total ponderado:"):
            break
        if not in_table or line.startswith(("fase", "fase")):
            continue
        parts = line.split()
        if len(parts) >= 4 and parts[3].endswith("%"):
            rows.append(
                {
                    "phase": parts[0],
                    "category": parts[1],
                    "cost": float(parts[2].replace(",", "")),
                    "pct": float(parts[3].rstrip("%")),
                }
            )
    return rows


def phase_costs(stdout):
    totals = {}
    for row in by_phase_rows(stdout):
        totals[row["phase"]] = totals.get(row["phase"], 0.0) + row["cost"]
    return totals


def expected_weighted(transcript, w_input, w_cache, w_output):
    return sum(
        ev.get("input_tokens", 0) * w_input
        + ev.get("cache_read_tokens", 0) * w_cache
        + ev.get("output_tokens", 0) * w_output
        for ev in transcript
    )


def indicator_value(stdout, label):
    prefix = label + ":"
    for line in stdout.splitlines():
        if line.startswith(prefix):
            return line.split(":", 1)[1].strip()
    raise AssertionError(f"Linha '{label}:' não encontrada em:\n{stdout}")


class TokenAuditByPhaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.large = self.write_transcript("large.jsonl", make_large_transcript())
        self.small = self.write_transcript("small.jsonl", make_small_transcript())

    def write_transcript(self, name, events):
        path = Path(self.tmp.name) / name
        lines = [json.dumps(ev, ensure_ascii=False) for ev in events]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def run_audit(self, *args):
        return subprocess.run(
            [sys.executable, str(AUDIT_PY), *args],
            capture_output=True,
            text=True,
        )

    def test_large_flow_phases_and_plan_write(self):
        result = self.run_audit(str(self.large), "--by-phase")
        self.assertEqual(result.returncode, 0, result.stderr)
        costs = phase_costs(result.stdout)
        self.assertEqual(
            set(costs),
            {
                "pre_plan",
                "plan_write",
                "slice:t1",
                "slice:t2",
                "validation",
                "post",
            },
        )
        self.assertAlmostEqual(costs["plan_write"], 1260.0, places=1)
        self.assertAlmostEqual(costs["slice:t1"], 3402.0, places=1)
        self.assertAlmostEqual(costs["slice:t2"], 504.0, places=1)
        self.assertAlmostEqual(costs["validation"], 1764.0 + 151.2, places=1)
        self.assertAlmostEqual(costs["post"], 857.0 + 136.1, places=1)

    def test_small_flow_dispatch_starts_validation(self):
        result = self.run_audit(str(self.small), "--by-phase")
        self.assertEqual(result.returncode, 0, result.stderr)
        costs = phase_costs(result.stdout)
        self.assertEqual(set(costs), {"pre_plan", "plan_write", "validation"})
        self.assertAlmostEqual(costs["validation"], 3402.0, places=1)

    def test_default_weights_warning_and_weighted_total(self):
        result = self.run_audit(str(self.large), "--by-phase")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("substitua pelos preços do provedor", result.stdout)
        self.assertIn("input=1, cache_read=0.1, output=5", result.stdout)
        expected = expected_weighted(make_large_transcript(), 1.0, 0.1, 5.0)
        self.assertIn(f"Total ponderado: {expected:,.1f}", result.stdout)
        for row in by_phase_rows(result.stdout):
            self.assertAlmostEqual(
                row["pct"],
                row["cost"] / expected * 100.0,
                places=1,
            )

    def test_custom_new_weight_flags(self):
        result = self.run_audit(
            str(self.large),
            "--by-phase",
            "--w-input", "2",
            "--w-cache", "0.5",
            "--w-output", "10",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("input=2, cache_read=0.5, output=10", result.stdout)
        expected = expected_weighted(make_large_transcript(), 2.0, 0.5, 10.0)
        self.assertIn(f"Total ponderado: {expected:,.1f}", result.stdout)
        costs = phase_costs(result.stdout)
        self.assertAlmostEqual(
            costs["slice:t1"],
            (2000 * 2 + 200 * 0.5 + 100 * 10) + (700 * 2 + 70 * 0.5 + 35 * 10),
            places=1,
        )

    def test_extra_indicators_counts(self):
        result = self.run_audit(str(self.large), "--by-phase")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            indicator_value(result.stdout, "Leituras de arquivo inteiro com >150 linhas"),
            "2",
        )
        self.assertEqual(
            indicator_value(result.stdout, "git diff sem --stat lidos"),
            "1",
        )
        self.assertEqual(
            indicator_value(result.stdout, "Tentativas por fatia"),
            "t1=1, t2=2",
        )
        self.assertEqual(indicator_value(result.stdout, "n_done"), "2 | accepted: -")

    def test_cost_per_accepted_via_done_and_flag(self):
        total = expected_weighted(make_large_transcript(), 1.0, 0.1, 5.0)
        by_done = self.run_audit(str(self.large), "--by-phase")
        self.assertEqual(by_done.returncode, 0, by_done.stderr)
        self.assertIn(
            f"custo_por_aceito: {total / 2:,.1f}",
            by_done.stdout,
        )
        with_flag = self.run_audit(str(self.large), "--by-phase", "--accepted", "5")
        self.assertEqual(with_flag.returncode, 0, with_flag.stderr)
        self.assertIn(f"custo_por_aceito: {total / 5:,.1f}", with_flag.stdout)
        small_total = expected_weighted(make_small_transcript(), 1.0, 0.1, 5.0)
        small_accepted = self.run_audit(
            str(self.small), "--by-phase", "--accepted", "4"
        )
        self.assertEqual(small_accepted.returncode, 0, small_accepted.stderr)
        self.assertIn(
            f"custo_por_aceito: {small_total / 4:,.1f}",
            small_accepted.stdout,
        )

    def test_help_lists_by_phase_and_weight_aliases(self):
        result = self.run_audit("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for flag in (
            "--by-phase",
            "--w-input",
            "--w-cache",
            "--w-output",
            "--accepted",
            "--weight-input",
            "--weight-cache-read",
            "--weight-output",
        ):
            self.assertIn(flag, result.stdout)


class TokenAuditStressFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write_transcript(self, name, events):
        path = Path(self.tmp.name) / name
        lines = [json.dumps(ev, ensure_ascii=False) for ev in events]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def run_audit(self, *args):
        return subprocess.run(
            [sys.executable, str(AUDIT_PY), *args],
            capture_output=True,
            text=True,
        )

    def test_queue_shell_variable_commands_counted(self):
        events = [
            {
                "step_index": 0,
                "type": "PLANNER_RESPONSE",
                "content": "start s1",
                "input_tokens": 100,
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": 'python3 "$Q" start --id s1'},
                    }
                ],
            },
            {"step_index": 1, "type": "GENERIC", "content": "started"},
            {
                "step_index": 2,
                "type": "PLANNER_RESPONSE",
                "content": "validating s1",
                "input_tokens": 100,
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": 'python3 "$Q" validating --id s1'},
                    }
                ],
            },
            {"step_index": 3, "type": "GENERIC", "content": "validating"},
            {
                "step_index": 4,
                "type": "PLANNER_RESPONSE",
                "content": "done s1",
                "input_tokens": 100,
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": 'python3 "$Q" done --id s1'},
                    }
                ],
            },
            {"step_index": 5, "type": "GENERIC", "content": "done"},
        ]
        path = self.write_transcript("shell_vars.jsonl", events)
        result = self.run_audit(str(path), "--by-phase")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            indicator_value(result.stdout, "Tentativas por fatia"), "s1=1"
        )
        self.assertEqual(
            indicator_value(result.stdout, "n_done"), "1 | accepted: -"
        )

    def test_by_phase_table_omits_zero_cost_rows(self):
        path = self.write_transcript("large.jsonl", make_large_transcript())
        result = self.run_audit(str(path), "--by-phase")
        self.assertEqual(result.returncode, 0, result.stderr)
        in_table = False
        table_lines = []
        for line in result.stdout.splitlines():
            if line.startswith("== Breakdown por fase x categoria =="):
                in_table = True
                continue
            if in_table and line.startswith("Total ponderado:"):
                break
            if in_table and line.startswith(("fase", "fase")):
                continue
            if in_table:
                table_lines.append(line)
        self.assertTrue(table_lines)
        for line in table_lines:
            self.assertNotIn("0.0%", line)

    def test_since_last_compact_filters_events_before_last_checkpoint(self):
        events = [
            {
                "step_index": 0,
                "type": "PLANNER_RESPONSE",
                "content": "old event",
                "input_tokens": 1000,
                "tool_calls": [],
            },
            {"step_index": 1, "type": "GENERIC", "content": "old output"},
            {
                "step_index": 2,
                "type": "CHECKPOINT",
                "content": "compact",
                "input_tokens": 100,
            },
            {
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "content": "new event",
                "input_tokens": 10,
                "tool_calls": [],
            },
            {"step_index": 4, "type": "GENERIC", "content": "new output"},
        ]
        path = self.write_transcript("compact.jsonl", events)
        full = self.run_audit(
            str(path), "--by-phase", "--w-cache", "0", "--w-output", "0"
        )
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertIn("Total ponderado: 1,110.0", full.stdout)
        self.assertIn("Eventos: 5", full.stdout)
        filtered = self.run_audit(
            str(path),
            "--by-phase",
            "--since-last-compact",
            "--w-cache", "0",
            "--w-output", "0",
        )
        self.assertEqual(filtered.returncode, 0, filtered.stderr)
        self.assertIn("Total ponderado: 110.0", filtered.stdout)
        self.assertIn("Eventos: 3", filtered.stdout)

        no_checkpoint = self.write_transcript(
            "no_compact.jsonl", make_small_transcript()
        )
        no_cp = self.run_audit(
            str(no_checkpoint),
            "--by-phase",
            "--since-last-compact",
            "--w-cache", "0",
            "--w-output", "0",
        )
        self.assertEqual(no_cp.returncode, 0, no_cp.stderr)
        self.assertIn("Eventos: 7", no_cp.stdout)


if __name__ == "__main__":
    unittest.main()
