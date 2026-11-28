"""F2 AC-3 unit: the four DSH overrides, an empty stdin and no controlling terminal."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402


class F2Ac3ShEnvUnit(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp(prefix="f2-ac3-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.sh = f2_shell.server(root).cell.namespace["sh"]

    def test_overrides_win_over_preset_values(self):
        preset = {
            "NO_COLOR": "0",
            "TERM": "xterm-256color",
            "PAGER": "less",
            "GIT_PAGER": "less",
            "F2_KEEP": "kept",
        }
        with mock.patch.dict(os.environ, preset):
            out = self.sh('echo "$NO_COLOR|$TERM|$PAGER|$GIT_PAGER|$F2_KEEP"').stdout
        self.assertEqual(out, "1|dumb|cat|cat|kept\n")

    def test_stdin_is_empty(self):
        self.assertEqual(
            self.sh("read line; echo rc=$?; cat | wc -c | tr -d ' '").stdout,
            "rc=1\n0\n",
        )

    def test_no_controlling_terminal(self):
        result = self.sh("tty; : < /dev/tty && echo opened || echo refused")
        self.assertEqual(result.stdout, "not a tty\nrefused\n")

    def test_command_leads_its_own_process_group(self):
        out = self.sh("echo $$ $(ps -o pgid= -p $$)").stdout.split()
        self.assertEqual(out[0], out[1])
        self.assertNotEqual(out[1], str(os.getpgrp()))


if __name__ == "__main__":
    unittest.main()
