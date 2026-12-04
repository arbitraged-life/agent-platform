"""Contract for disposable hosted CI commands; no shell or network involved."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from ci_checks.process import RunOptions, run, tool


def python(code):
    return (sys.executable, '-I', '-c', code)


class CommandBoundaryTests(unittest.TestCase):
    def test_only_declared_tools_from_absolute_runner_path_entries(self):
        with self.assertRaises(FileNotFoundError):
            tool('git', path=os.pathsep.join(('', '.', 'node_modules/.bin')))
        with self.assertRaises(ValueError):
            tool('sh', path=os.defpath)
        with self.assertRaises(ValueError):
            run(('git', '--version'))

    def test_binary_stdin_and_exit_status_without_mixing_diagnostics(self):
        command = python('import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); '
                         'sys.stderr.write("diagnostic"); sys.exit(7)')
        result = run(command, input_data=b'\x00\xff')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (7, b'\x00\xff', b'diagnostic'))
        combined = run(command, RunOptions(merge_stderr=True))
        self.assertEqual((combined.returncode, combined.stdout, combined.stderr), (7, b'diagnostic', b''))

    def test_reports_overflow_before_waiting_for_process_exit(self):
        command = python('import os, time; os.write(2, b"x" * 1025); time.sleep(30)')
        with self.assertRaisesRegex(ValueError, 'exceeded bound'):
            run(command, RunOptions(timeout=5, limit=1024))

    def test_timeout_reaps_a_descendant_holding_a_report_pipe_after_parent_exits(self):
        command = python('import os, time; pid = os.fork(); os._exit(0) if pid else time.sleep(30)')
        with self.assertRaises(TimeoutError):
            run(command, RunOptions(timeout=0.5))

    def test_quiet_mode_discards_output_without_masking_the_exit_code(self):
        result = run(python('import sys; print("private report"); sys.exit(4)'), RunOptions(limit=0))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (4, b'', b''))
