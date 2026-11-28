"""F3 AC-1 unit: read_file returns numbered lines, exactly, with no cap of its own."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))
import f2_shell  # noqa: E402


class F3Ac1ReadUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="f3-ac1-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.server = f2_shell.server(str(self.root))
        self.read_file = self.server.cell.namespace["read_file"]

    def write(self, name: str, data: bytes) -> str:
        (self.root / name).write_bytes(data)
        return name

    def test_a_window_of_a_120_line_file(self):
        name = self.write(
            "a.py", "".join(f"line {i}\n" for i in range(1, 121)).encode()
        )
        whole = self.read_file(name)
        self.assertEqual(
            whole.split("\n")[:3],
            ["a.py: lines 1-120 of 120 (end of file)", "1: line 1", "2: line 2"],
        )
        self.assertEqual(whole.split("\n")[-1], "120: line 120")
        self.assertEqual(
            self.read_file(name, offset=51, limit=10),
            "a.py: lines 51-60 of 120\n"
            + "\n".join(f"{i}: line {i}" for i in range(51, 61)),
        )
        self.assertEqual(
            self.read_file(name, offset=115, limit=10).split("\n")[0],
            "a.py: lines 115-120 of 120 (end of file)",
        )

    def test_the_default_limit_is_2000_lines(self):
        name = self.write("big.txt", b"x\n" * 2500)
        self.assertEqual(
            self.read_file(name).split("\n")[0], "big.txt: lines 1-2000 of 2500"
        )
        self.assertEqual(
            self.read_file(name, offset=2001).split("\n")[0],
            "big.txt: lines 2001-2500 of 2500 (end of file)",
        )

    def test_a_long_line_is_returned_whole(self):
        line = "y" * 5000
        name = self.write("long.txt", (line + "\n").encode())
        self.assertEqual(
            self.read_file(name), f"long.txt: lines 1-1 of 1 (end of file)\n1: {line}"
        )

    def test_empty_no_final_newline_crlf_and_bom(self):
        self.assertEqual(
            self.read_file(self.write("empty.txt", b"")),
            "empty.txt: lines 0-0 of 0 (end of file)",
        )
        self.assertEqual(
            self.read_file(self.write("tail.txt", b"a\nb")),
            "tail.txt: lines 1-2 of 2 (end of file)\n1: a\n2: b",
        )
        self.assertEqual(
            self.read_file(self.write("crlf.txt", b"a\r\nb\r\n")),
            "crlf.txt: lines 1-2 of 2 (end of file)\n1: a\n2: b",
        )
        self.assertEqual(
            self.read_file(self.write("bom.txt", b"\xef\xbb\xbfhi\n")),
            "bom.txt: lines 1-1 of 1 (end of file)\n1: hi",
        )
        self.assertEqual(
            self.read_file(self.write("blank.txt", b"\n\n")),
            "blank.txt: lines 1-2 of 2 (end of file)\n1: \n2: ",
        )

    def test_offset_out_of_range_and_bad_arguments(self):
        name = self.write("three.txt", b"1\n2\n3\n")
        with self.assertRaises(ValueError) as caught:
            self.read_file(name, offset=4)
        self.assertEqual(
            str(caught.exception), "offset 4 is out of range for three.txt (3 lines)"
        )
        with self.assertRaises(ValueError) as caught:
            self.read_file(self.write("e.txt", b""), offset=2)
        self.assertEqual(
            str(caught.exception), "offset 2 is out of range for e.txt (0 lines)"
        )
        for kwargs in ({"offset": True}, {"limit": 1.0}, {"offset": "1"}):
            with self.assertRaises(TypeError) as caught:
                self.read_file(name, **kwargs)
            self.assertEqual(str(caught.exception), "offset and limit must be integers")
        for kwargs in ({"offset": 0}, {"limit": 0}, {"limit": -1}):
            with self.assertRaises(ValueError) as caught:
                self.read_file(name, **kwargs)
            self.assertEqual(
                str(caught.exception), "offset and limit must be at least 1"
            )

    def test_the_result_is_only_a_string(self):
        name = self.write("secret.txt", b"F3-FILE-SENTINEL\n")
        result = f2_shell.run(self.server, f"x = read_file({name!r})")
        self.assertEqual((result["outcome"], result["outputs"]), ({"kind": "ok"}, []))
        self.assertIsInstance(self.server.cell.namespace["x"], str)


if __name__ == "__main__":
    unittest.main()
