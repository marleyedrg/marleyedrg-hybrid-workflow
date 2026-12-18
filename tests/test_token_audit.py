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


if __name__ == "__main__":
    unittest.main()
