"""check_public_text.py rejects machine paths, private addresses and account names."""

import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import check_public_text  # noqa: E402  (needs the sys.path entry above)

REJECTED = (
    "cd /Volumes" + "/Disk/work",
    "open /Users/" + "someone/notes.md",
    "ls /home/" + "someone/project",
    "curl http://192.168." + "1.20:9000/mcp",
    "ssh 10.0." + "0.5",
    "git@" + check_public_text.NAMES[2] + ":x/y.git",
)
ACCEPTED = (
    "Path('/Users/x/.dsh')",
    "http://127.0.0.1:8931/mcp",
    "version 3.10.0.2",
    "~/.cache/watt-code/dsh",
)


class PublicText(unittest.TestCase):
    def test_private_details_are_rejected(self):
        for line in REJECTED:
            self.assertEqual(len(check_public_text.line_problems(line)), 1, line)

    def test_test_values_and_loopback_pass(self):
        for line in ACCEPTED:
            self.assertEqual(check_public_text.line_problems(line), [], line)

    def test_this_repository_is_clean(self):
        self.assertEqual(check_public_text.problems(ROOT), [])


if __name__ == "__main__":
    unittest.main()
