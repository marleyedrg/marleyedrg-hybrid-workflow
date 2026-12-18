import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DISPATCH = REPO_ROOT / "bin" / "herdr-dispatch"
PANE_ID = "pane-42"

FAKE_HERDR = """#!/usr/bin/env python3
import json
import os
import re
import sys

log_path = os.environ.get("FAKE_HERDR_LOG")
args = sys.argv[1:]


def log(entry):
    if log_path:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(entry + "\\n")


if not args or args[0] != "pane":
    sys.exit("fake herdr: expected pane subcommand")

sub = args[1] if len(args) > 1 else ""

if sub == "list":
    print(json.dumps({"result": {"panes": [{"pane_id": "pane-1", "focused": True}]}}))
elif sub == "split":
    print(json.dumps({"result": {"pane": {"pane_id": "__PANE_ID__"}}}))
elif sub == "send-text":
    cmd = args[3] if len(args) > 3 else ""
    log("send-text")
    match = re.search(r"HERDR_DONE_FILE=(\\S+)", cmd)
    if match:
        with open(match.group(1), "w", encoding="utf-8") as fh:
            fh.write("1700000000.000000\\n")
elif sub == "send-keys":
    log("send-keys")
elif sub == "close":
    log("close")
elif sub == "read":
    log("read")
    if os.environ.get("FAKE_HERDR_READ_FAIL"):
        sys.stderr.write("fake herdr: read failed\\n")
        sys.exit(1)
    path = os.environ.get("FAKE_HERDR_READ_OUTPUT")
    if path:
        with open(path, encoding="utf-8") as fh:
            sys.stdout.write(fh.read())
else:
    sys.exit("fake herdr: unknown pane subcommand %r" % sub)
""".replace("__PANE_ID__", PANE_ID)


class DispatchWaitSummaryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.bin_dir = self.tmp / "bin"
        self.bin_dir.mkdir()
        fake = self.bin_dir / "herdr"
        fake.write_text(FAKE_HERDR, encoding="utf-8")
        fake.chmod(0o755)
        self.log = self.tmp / "herdr.log"
        self.pane_out = self.tmp / "pane.txt"
        self.work = self.tmp / "work"
        self.work.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def run_dispatch(self, pane_text="", read_fail=False):
        env = dict(os.environ)
        env["PATH"] = str(self.bin_dir) + os.pathsep + env.get("PATH", "")
        env["HOME"] = str(self.tmp)
        env["FAKE_HERDR_LOG"] = str(self.log)
        env["FAKE_HERDR_READ_OUTPUT"] = str(self.pane_out)
        env.pop("HYBRID_WORKER", None)
        env.pop("HYBRID_WORKER_CMD", None)
        env.pop("DELEGATE_ACTIVE", None)
        if read_fail:
            env["FAKE_HERDR_READ_FAIL"] = "1"
        else:
            env.pop("FAKE_HERDR_READ_FAIL", None)
        self.pane_out.write_text(pane_text, encoding="utf-8")
        return subprocess.run(
            [
                "bash",
                str(DISPATCH),
                "--wait",
                "--close",
                "--timeout",
                "20",
                str(self.work),
                "Execute Slice t1",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    def test_wait_close_prints_report_block(self):
        pane_text = (
            "comando antigo\n"
            "step 1\n"
            "step 2\n"
            "\n"
            "RELATÓRIO\n"
            "status: ok\n"
            "\n"
            "arquivos: 2\n"
            "testes: verdes\n"
            "\n\n"
        )
        result = self.run_dispatch(pane_text)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], PANE_ID)
        block = lines[1:]
        self.assertEqual(block[0], "RELATÓRIO")
        self.assertIn("status: ok", block)
        self.assertIn("arquivos: 2", block)
        self.assertNotIn("step 1", block)
        self.assertNotIn("comando antigo", block)
        self.assertNotIn("", block)

    def test_wait_close_falls_back_to_last_lines(self):
        pane_lines = ["linha %d" % i for i in range(1, 21)]
        pane_text = "\n".join(pane_lines) + "\n\n\n"
        result = self.run_dispatch(pane_text)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], PANE_ID)
        block = lines[1:]
        self.assertEqual(len(block), 15)
        self.assertEqual(block[0], "linha 6")
        self.assertEqual(block[-1], "linha 20")

    def test_wait_close_survives_read_failure(self):
        result = self.run_dispatch("RELATÓRIO\nstatus: ok\n", read_fail=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], PANE_ID)
        self.assertEqual(lines[1:], [])
        log = self.log.read_text(encoding="utf-8")
        self.assertIn("read", log)
        self.assertIn("close", log)


if __name__ == "__main__":
    unittest.main()
