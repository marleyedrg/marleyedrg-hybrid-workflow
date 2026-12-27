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
    cmd_path = os.environ.get("FAKE_HERDR_CMD_FILE")
    if cmd_path:
        with open(cmd_path, "w", encoding="utf-8") as fh:
            fh.write(cmd + "\\n")
    log("send-text")
    match = re.search(r"HERDR_DONE_FILE=(\\S+)", cmd)
    if match and not os.environ.get("FAKE_HERDR_NO_DONE"):
        with open(match.group(1), "w", encoding="utf-8") as fh:
            fh.write("1700000000.000000\\n")
elif sub == "send-keys":
    log(" ".join(args))
elif sub == "close":
    log(" ".join(args))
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
        self.cmd_file = self.tmp / "cmd.txt"
        self.pane_out = self.tmp / "pane.txt"
        self.work = self.tmp / "work"
        self.work.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def run_dispatch(self, pane_text="", read_fail=False, extra_args=None, extra_env=None):
        env = dict(os.environ)
        env["PATH"] = str(self.bin_dir) + os.pathsep + env.get("PATH", "")
        env["HOME"] = str(self.tmp)
        env["FAKE_HERDR_LOG"] = str(self.log)
        env["FAKE_HERDR_CMD_FILE"] = str(self.cmd_file)
        env["FAKE_HERDR_READ_OUTPUT"] = str(self.pane_out)
        env.pop("HYBRID_WORKER", None)
        env.pop("HYBRID_WORKER_CMD", None)
        env.pop("HYBRID_EF_MODEL", None)
        env.pop("HYBRID_EF_EFFORT", None)
        env.pop("HYBRID_NORMAL_MODEL", None)
        env.pop("HYBRID_NORMAL_EFFORT", None)
        env.pop("HYBRID_WORKER_LOW", None)
        env.pop("HYBRID_WORKER_MEDIUM", None)
        env.pop("HYBRID_WORKER_HIGH", None)
        env.pop("DELEGATE_ACTIVE", None)
        if extra_env:
            env.update(extra_env)
        self.cmd_file.unlink(missing_ok=True)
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
                *(extra_args or []),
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
            "old command\n"
            "step 1\n"
            "step 2\n"
            "\n"
            "REPORT\n"
            "status: ok\n"
            "\n"
            "files: 2\n"
            "tests: green\n"
            "\n\n"
        )
        result = self.run_dispatch(pane_text)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], PANE_ID)
        block = lines[1:]
        self.assertEqual(block[0], "REPORT")
        self.assertIn("status: ok", block)
        self.assertIn("files: 2", block)
        self.assertNotIn("step 1", block)
        self.assertNotIn("old command", block)
        self.assertNotIn("", block)

    def test_wait_close_falls_back_to_last_lines(self):
        pane_lines = ["line %d" % i for i in range(1, 21)]
        pane_text = "\n".join(pane_lines) + "\n\n\n"
        result = self.run_dispatch(pane_text)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], PANE_ID)
        block = lines[1:]
        self.assertEqual(len(block), 15)
        self.assertEqual(block[0], "line 6")
        self.assertEqual(block[-1], "line 20")

    def test_wait_close_survives_read_failure(self):
        result = self.run_dispatch("REPORT\nstatus: ok\n", read_fail=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], PANE_ID)
        self.assertEqual(lines[1:], [])
        log = self.log.read_text(encoding="utf-8")
        self.assertIn("read", log)
        self.assertIn("close", log)


class WatchdogTests(DispatchWaitSummaryTests):
    WD_ENV = {"HYBRID_WATCHDOG_INTERVAL": "1", "HYBRID_WATCHDOG_STALL": "2"}

    def test_watchdog_error_loop_exits_125(self):
        pane = "working...\nError: build failed for mod 123\nError: build failed for mod 456\nagain\n"
        result = self.run_dispatch(
            pane,
            extra_args=["--watchdog"],
            extra_env={**self.WD_ENV, "FAKE_HERDR_NO_DONE": "1"},
        )
        self.assertEqual(result.returncode, 125, result.stdout + result.stderr)
        self.assertIn("[watchdog]", result.stdout)
        self.assertIn("repetitive error loop", result.stdout)
        self.assertIn("Error: build failed", result.stdout)

    def test_watchdog_abort_sends_ctrl_c_and_closes_pane(self):
        pane = "working...\nError: build failed for mod 123\nError: build failed for mod 456\nagain\n"
        result = self.run_dispatch(
            pane,
            extra_args=["--watchdog"],
            extra_env={**self.WD_ENV, "FAKE_HERDR_NO_DONE": "1"},
        )
        self.assertEqual(result.returncode, 125, result.stdout + result.stderr)
        log = self.log.read_text(encoding="utf-8").splitlines()
        self.assertIn("pane send-keys %s C-c" % PANE_ID, log)
        self.assertIn("pane close %s" % PANE_ID, log)
        self.assertLess(
            log.index("pane send-keys %s C-c" % PANE_ID),
            log.index("pane close %s" % PANE_ID),
        )

    def test_watchdog_stall_exits_125(self):
        result = self.run_dispatch(
            "still thinking...\n",
            extra_args=["--watchdog"],
            extra_env={**self.WD_ENV, "FAKE_HERDR_NO_DONE": "1"},
        )
        self.assertEqual(result.returncode, 125, result.stdout + result.stderr)
        self.assertIn("[watchdog]", result.stdout)
        self.assertIn("stall", result.stdout)
        self.assertIn("still thinking...", result.stdout)

    def test_watchdog_normal_completion_exits_0(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n",
            extra_args=["--watchdog"],
            extra_env=self.WD_ENV,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("[watchdog]", result.stdout)
        self.assertIn("REPORT", result.stdout)

    def test_watchdog_on_by_default_with_wait(self):
        pane = "working...\nError: build failed for mod 123\nError: build failed for mod 456\nagain\n"
        result = self.run_dispatch(
            pane,
            extra_env={**self.WD_ENV, "FAKE_HERDR_NO_DONE": "1"},
        )
        self.assertEqual(result.returncode, 125, result.stdout + result.stderr)
        self.assertIn("[watchdog]", result.stdout)
        self.assertIn("repetitive error loop", result.stdout)

    def test_no_watchdog_disables_default_watchdog(self):
        pane = "working...\nError: build failed for mod 123\nError: build failed for mod 456\nagain\n"
        result = self.run_dispatch(
            pane,
            extra_args=["--no-watchdog"],
            extra_env={**self.WD_ENV, "FAKE_HERDR_NO_DONE": "1"},
        )
        # Watchdog off: no 125 abort; wait runs to --timeout (20s in fixture) -> 124.
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertNotIn("[watchdog]", result.stdout)


class TimeoutCloseTests(DispatchWaitSummaryTests):
    def test_timeout_with_close_sends_ctrl_c_and_closes_pane_before_exit_124(self):
        # run_dispatch already passes --close; override --timeout to 2s
        # (later --timeout wins) and suppress the done file so the wait
        # only ends via timeout. Watchdog off so 125 cannot pre-empt 124.
        result = self.run_dispatch(
            "still working...\n",
            extra_args=["--no-watchdog", "--timeout", "2"],
            extra_env={"FAKE_HERDR_NO_DONE": "1"},
        )
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertIn("timed out", result.stderr)
        log = self.log.read_text(encoding="utf-8").splitlines()
        self.assertIn("pane send-keys %s C-c" % PANE_ID, log)
        self.assertIn("pane close %s" % PANE_ID, log)
        self.assertLess(
            log.index("pane send-keys %s C-c" % PANE_ID),
            log.index("pane close %s" % PANE_ID),
        )


class ModeTests(DispatchWaitSummaryTests):
    def sent_cmd(self):
        return self.cmd_file.read_text(encoding="utf-8")

    def test_default_mode_is_normal(self):
        result = self.run_dispatch("REPORT\nstatus: ok\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "command-code --yolo --model deepseek/deepseek-v4.1-flash --effort off",
            self.sent_cmd(),
        )

    def test_mode_normal(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n", extra_args=["--mode", "normal"]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "command-code --yolo --model deepseek/deepseek-v4.1-flash --effort off",
            self.sent_cmd(),
        )

    def test_mode_ef(self):
        result = self.run_dispatch("REPORT\nstatus: ok\n", extra_args=["--mode", "ef"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "command-code --yolo --model meta/muse-ember-1.1 --effort low",
            self.sent_cmd(),
        )

    def test_invalid_mode_exits_1_with_stderr(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n", extra_args=["--mode", "bogus"]
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid mode", result.stderr)

    def test_env_overrides(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n",
            extra_args=["--mode", "ef"],
            extra_env={
                "HYBRID_EF_MODEL": "custom/ef-model",
                "HYBRID_EF_EFFORT": "high",
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--model custom/ef-model", self.sent_cmd())
        self.assertIn("--effort high", self.sent_cmd())
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n",
            extra_args=["--mode", "normal"],
            extra_env={
                "HYBRID_NORMAL_MODEL": "custom/normal-model",
                "HYBRID_NORMAL_EFFORT": "medium",
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--model custom/normal-model", self.sent_cmd())
        self.assertIn("--effort medium", self.sent_cmd())

    def test_empty_env_override_omits_effort(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n",
            extra_args=["--mode", "normal"],
            extra_env={"HYBRID_NORMAL_EFFORT": ""},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        cmd = self.sent_cmd()
        self.assertIn("--model deepseek/deepseek-v4.1-flash", cmd)
        self.assertNotIn("--effort", cmd)
        self.assertNotIn("''", cmd)


class RoleTests(DispatchWaitSummaryTests):
    def sent_cmd(self):
        return self.cmd_file.read_text(encoding="utf-8")

    def test_role_backend_resolves_model_effort_and_skill(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n", extra_args=["--role", "backend"]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        cmd = self.sent_cmd()
        self.assertIn("--model deepseek/deepseek-v4.1-flash", cmd)
        self.assertIn("--effort low", cmd)
        self.assertIn("--skill ", cmd)
        self.assertIn("backend", cmd)

    def test_role_respects_mode_default_role(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n",
            extra_args=["--role", "default", "--mode", "ef"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        cmd = self.sent_cmd()
        self.assertIn("--model meta/muse-ember-1.1", cmd)
        self.assertIn("--effort low", cmd)

    def test_role_reviewer_medium_effort(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n", extra_args=["--role", "reviewer"]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        cmd = self.sent_cmd()
        self.assertIn("--model deepseek/deepseek-v4.1-flash", cmd)
        self.assertIn("--effort medium", cmd)

    def test_explicit_worker_overrides_role_worker(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n",
            extra_args=["--role", "backend", "--worker", "claude"],
            extra_env={"FAKE_HERDR_NO_DONE": "1"},
        )
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        cmd = self.sent_cmd()
        self.assertIn("claude -p --dangerously-skip-permissions", cmd)

    def test_unknown_role_exits_nonzero(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n", extra_args=["--role", "nonexistent"]
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown role", result.stderr)

    def test_name_passes_n_flag_to_command_code(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n", extra_args=["--name", "slice-t6"]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        cmd = self.sent_cmd()
        self.assertIn("-n slice-t6", cmd)
        self.assertIn("command-code --yolo", cmd)

    def test_name_with_role(self):
        result = self.run_dispatch(
            "REPORT\nstatus: ok\n",
            extra_args=["--role", "tests", "--name", "t6-tests"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-n t6-tests", self.sent_cmd())


class DoneFileTests(DispatchWaitSummaryTests):
    def run_nonblocking(self, done_file, extra_args=None, extra_env=None):
        env = dict(os.environ)
        env["PATH"] = str(self.bin_dir) + os.pathsep + env.get("PATH", "")
        env["HOME"] = str(self.tmp)
        env["FAKE_HERDR_LOG"] = str(self.log)
        env["FAKE_HERDR_CMD_FILE"] = str(self.cmd_file)
        for key in (
            "HYBRID_WORKER",
            "HYBRID_WORKER_CMD",
            "HYBRID_EF_MODEL",
            "HYBRID_EF_EFFORT",
            "HYBRID_NORMAL_MODEL",
            "HYBRID_NORMAL_EFFORT",
            "HYBRID_WORKER_LOW",
            "HYBRID_WORKER_MEDIUM",
            "HYBRID_WORKER_HIGH",
            "DELEGATE_ACTIVE",
        ):
            env.pop(key, None)
        if extra_env:
            env.update(extra_env)
        self.cmd_file.unlink(missing_ok=True)
        return subprocess.run(
            [
                "bash",
                str(DISPATCH),
                "--done-file",
                str(done_file),
                *(extra_args or []),
                str(self.work),
                "Execute Slice t6",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )

    def test_done_file_sets_env_without_blocking_and_persists(self):
        done_file = self.tmp / "custom-done"
        result = self.run_nonblocking(done_file)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], PANE_ID)
        cmd = self.cmd_file.read_text(encoding="utf-8")
        self.assertIn("HERDR_DONE_FILE=%s" % done_file, cmd)
        self.assertTrue(done_file.exists())
        self.assertEqual(done_file.read_text(encoding="utf-8").strip(), "1700000000.000000")

    def test_done_file_with_role_is_nonblocking(self):
        done_file = self.tmp / "role-done"
        result = self.run_nonblocking(done_file, extra_args=["--role", "backend"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], PANE_ID)
        self.assertIn("--skill ", self.cmd_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
