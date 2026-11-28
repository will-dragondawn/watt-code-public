"""The runtime only accepts the owner-created `/opt/wc` socket location.

`validate_socket_path` is the single gate: the socket root must exist as a real
directory owned by the current user with mode exactly 0700, the socket path must
be derived from the runtime id, and an existing path is never removed or
replaced (leftovers belong to the host registry). Failures name the owner's
creation command and never fall back.
"""

import contextlib
import io
import os
import socket
import stat
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

RUNTIME = Path(__file__).resolve().parents[3] / "watt_code_runtime"
sys.path.insert(0, str(RUNTIME))
import server  # noqa: E402

RUNTIME_ID = "rt1_12345678-1234-4123-8123-123456789abc"


class SocketPathTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "wc"
        self.root.mkdir(mode=0o700)
        os.chmod(self.root, 0o700)
        self.socket_path = self.root / f"{RUNTIME_ID}.sock"

    def validate(self, socket_path=None, *, root=None, **kwargs):
        server.validate_socket_path(
            str(self.socket_path if socket_path is None else socket_path),
            RUNTIME_ID,
            root=str(self.root if root is None else root),
            **kwargs,
        )

    def assert_rejected(self, message_fragment, socket_path=None, **kwargs):
        with self.assertRaises(server.SocketPathError) as caught:
            self.validate(socket_path=socket_path, **kwargs)
        message = str(caught.exception)
        self.assertIn(message_fragment, message)
        return message

    def test_the_owner_created_root_is_accepted(self):
        self.assertIsNone(self.validate())
        self.assertFalse(self.socket_path.exists())

    def test_production_location_is_fixed(self):
        self.assertEqual(server.SOCKET_ROOT, "/opt/wc")
        self.assertEqual(
            server.OWNER_COMMAND,
            'sudo mkdir -m 700 /opt/wc && sudo chown "$USER" /opt/wc',
        )
        self.assertEqual(server.MAX_SOCKET_PATH_BYTES, 103)

    def test_a_missing_root_shows_the_owner_command(self):
        self.root.rmdir()
        message = self.assert_rejected("does not exist")
        self.assertIn(server.OWNER_COMMAND, message)
        self.assertFalse(self.root.exists())

    def test_a_root_that_is_not_a_directory_is_rejected(self):
        self.root.rmdir()
        self.root.write_text("not a directory", encoding="utf-8")
        message = self.assert_rejected("is not a directory")
        self.assertIn(server.OWNER_COMMAND, message)

    def test_a_symlinked_root_is_rejected(self):
        target = self.base / "real-wc"
        self.root.rename(target)
        self.root.symlink_to(target)
        message = self.assert_rejected("is a symlink")
        self.assertIn(server.OWNER_COMMAND, message)

    def test_a_root_with_the_wrong_mode_is_rejected(self):
        os.chmod(self.root, 0o755)
        message = self.assert_rejected("mode 0755, expected 0700")
        self.assertIn(server.OWNER_COMMAND, message)

    def test_a_root_owned_by_another_uid_is_rejected(self):
        message = self.assert_rejected("owned by uid", expected_uid=os.getuid() + 1)
        self.assertIn(server.OWNER_COMMAND, message)

    def test_a_socket_path_not_derived_from_the_runtime_id_is_rejected(self):
        message = self.assert_rejected(
            "registered location", socket_path=self.root / "control.sock"
        )
        self.assertIn(str(self.root / f"{RUNTIME_ID}.sock"), message)

    def test_an_overlong_socket_path_is_rejected(self):
        deep = self.root / ("a" * 60)
        deep.mkdir(mode=0o700)
        os.chmod(deep, 0o700)
        long_path = deep / f"{RUNTIME_ID}.sock"
        self.assertGreater(
            len(str(long_path).encode("utf-8")), server.MAX_SOCKET_PATH_BYTES
        )
        self.assert_rejected("longer than", socket_path=long_path, root=str(deep))

    def test_a_leftover_socket_is_rejected_and_kept(self):
        leftover = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(leftover.close)
        leftover.bind(str(self.socket_path))
        leftover.listen(1)
        self.assert_rejected("already exists")
        self.assertTrue(stat.S_ISSOCK(self.socket_path.lstat().st_mode))

    def test_a_stale_socket_file_is_rejected_and_kept(self):
        leftover = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        leftover.bind(str(self.socket_path))
        leftover.close()
        self.assert_rejected("already exists")
        self.assertTrue(self.socket_path.exists())

    def test_a_symlinked_socket_path_is_rejected_and_kept(self):
        elsewhere = self.base / "elsewhere.sock"
        elsewhere.write_text("x", encoding="utf-8")
        self.socket_path.symlink_to(elsewhere)
        self.assert_rejected("is a symlink")
        self.assertTrue(self.socket_path.is_symlink())
        self.assertTrue(elsewhere.exists())

    def test_a_regular_file_at_the_socket_path_is_rejected_and_kept(self):
        self.socket_path.write_text("leftover", encoding="utf-8")
        self.assert_rejected("is not a Unix socket")
        self.assertEqual(self.socket_path.read_text(encoding="utf-8"), "leftover")

    def test_the_entry_point_refuses_a_foreign_socket_location(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = server.main(
                [
                    "--runtime-id",
                    RUNTIME_ID,
                    "--socket",
                    str(self.base / "control.sock"),
                    "--log-dir",
                    str(self.base / "logs"),
                    "--services",
                    str(self.base / "services.json"),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("registered location", stderr.getvalue())
        self.assertFalse((self.base / "logs").exists())


if __name__ == "__main__":
    unittest.main()
