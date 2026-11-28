"""service-instructions AC-3/AC-4 unit (R1, R2, R4): the one validator, and what the scan's result line carries."""

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
RUNTIME = ROOT / "packages" / "runtime" / "watt_code_runtime"
sys.path.insert(0, str(RUNTIME))

import instructions  # noqa: E402
import mcp_http  # noqa: E402
import service_scan  # noqa: E402

KEY = "com.dragon-dawn-workshop/instructions"
ADDRESS = ("/opt/wc/relay-000000000000.sock", None, "reader", "sr1_11111111-1111-4111-8111-111111111111")  # fmt: skip


def section(ident: str = "rules", title: str = "Rules", text: str = "- one") -> dict:
    return {"id": ident, "title": title, "text": text}


def problem(value: object) -> str:
    try:
        instructions.read_instructions({KEY: value})
    except instructions.InstructionsError as error:
        return str(error)
    raise AssertionError(f"accepted: {value!r}")


class Accepted(unittest.TestCase):
    def test_the_key_is_the_agreed_one(self) -> None:
        self.assertEqual(mcp_http.INSTRUCTIONS_KEY, KEY)

    def test_no_key_is_no_instructions(self) -> None:
        self.assertIsNone(instructions.read_instructions({}))
        self.assertIsNone(
            instructions.read_instructions({"io.modelcontextprotocol/serverInfo": {}})
        )

    def test_an_empty_list_is_accepted(self) -> None:
        self.assertEqual(
            instructions.read_instructions({KEY: {"v": 1, "sections": []}}), []
        )

    def test_three_sections_keep_the_services_order_and_text(self) -> None:
        sections = [
            section("zeta", "Last letter first", "  text with\n\nblank lines\n"),
            section("a", "A", "x"),
            section("m-2", "Ünïcode · title", "正文"),
        ]
        self.assertEqual(
            instructions.read_instructions({KEY: {"v": 1, "sections": sections}}),
            sections,
        )

    def test_the_longest_id_is_64_characters(self) -> None:
        ident = "a" * 64
        self.assertEqual(
            instructions.read_instructions(
                {KEY: {"v": 1, "sections": [section(ident)]}}
            ),
            [section(ident)],
        )


class Refused(unittest.TestCase):
    """Each fixed message, and the order the checks run in."""

    def doc(self, *sections: object) -> dict:
        return {"v": 1, "sections": list(sections)}

    def test_every_message(self) -> None:
        cases = [
            ([], "instructions: not an object"),
            ("text", "instructions: not an object"),
            (None, "instructions: not an object"),
            ({"v": 1, "sections": [], "extra": 1}, 'instructions: unknown key "extra"'),
            ({"sections": []}, 'instructions: missing "v"'),
            ({"v": 1}, 'instructions: missing "sections"'),
            ({"v": 2, "sections": []}, "instructions: unsupported version 2"),
            ({"v": "1", "sections": []}, 'instructions: unsupported version "1"'),
            ({"v": True, "sections": []}, "instructions: unsupported version true"),
            ({"v": None, "sections": []}, "instructions: unsupported version null"),
            ({"v": 1, "sections": {}}, "instructions: sections must be a list"),
            (self.doc(section(), "text"), "instructions: section 2 is not an object"),
            (
                self.doc({**section(), "order": 1}),
                'instructions: section 1 has an unknown or missing key "order"',
            ),
            (
                self.doc({"id": "rules", "title": "Rules"}),
                'instructions: section 1 has an unknown or missing key "text"',
            ),
            (
                self.doc(section("Using")),
                "instructions: section 1: id must match [a-z][a-z0-9-]* and have at most 64 characters",
            ),
            (
                self.doc(section("a" * 65)),
                "instructions: section 1: id must match [a-z][a-z0-9-]* and have at most 64 characters",
            ),
            (
                self.doc(section("rules\n")),
                "instructions: section 1: id must match [a-z][a-z0-9-]* and have at most 64 characters",
            ),
            (
                self.doc(section(7)),
                "instructions: section 1: id must match [a-z][a-z0-9-]* and have at most 64 characters",
            ),
            (
                self.doc(section("a"), section("b"), section("a")),
                'instructions: section 3: id "a" is used twice',
            ),
            (
                self.doc(section(title="two\nlines")),
                "instructions: section 1: title must be one non-empty line",
            ),
            (
                self.doc(section(title="carriage\rreturn")),
                "instructions: section 1: title must be one non-empty line",
            ),
            (
                self.doc(section(title="  \t ")),
                "instructions: section 1: title must be one non-empty line",
            ),
            (
                self.doc(section(title=3)),
                "instructions: section 1: title must be one non-empty line",
            ),
            (
                self.doc(section(text=" \n\t ")),
                "instructions: section 1: text must be a non-empty string",
            ),
            (
                self.doc(section(text=["x"])),
                "instructions: section 1: text must be a non-empty string",
            ),
        ]
        for value, message in cases:
            with self.subTest(message=message, value=value):
                self.assertEqual(problem(value), message)

    def test_every_message_is_one_of_the_fixed_ones(self) -> None:
        self.assertEqual(len(instructions.MESSAGES), 11)
        for text in instructions.MESSAGES.values():
            self.assertTrue(text.isascii() and text.startswith("instructions: "))

    def test_the_first_problem_in_the_check_order_is_the_one_reported(self) -> None:
        # unknown keys (sorted) before missing keys, before the version, before sections
        self.assertEqual(problem({"z": 1, "b": 2}), 'instructions: unknown key "b"')
        self.assertEqual(problem({"v": 2, "x": 1}), 'instructions: unknown key "x"')
        self.assertEqual(problem({}), 'instructions: missing "v"')
        self.assertEqual(problem({"v": 2}), 'instructions: missing "sections"')
        self.assertEqual(
            problem({"v": 2, "sections": "no"}), "instructions: unsupported version 2"
        )
        # inside one section: keys, id, duplicate, title, text
        bad_all = {"id": "Bad", "title": "", "text": "", "more": 1}
        self.assertEqual(
            problem(self.doc(bad_all)),
            'instructions: section 1 has an unknown or missing key "more"',
        )
        self.assertEqual(
            problem(self.doc(section("Bad", "", ""))),
            "instructions: section 1: id must match [a-z][a-z0-9-]* and have at most 64 characters",
        )
        self.assertEqual(
            problem(self.doc(section("a"), section("a", "", ""))),
            'instructions: section 2: id "a" is used twice',
        )
        self.assertEqual(
            problem(self.doc(section("a", "", ""))),
            "instructions: section 1: title must be one non-empty line",
        )
        # an earlier section's problem wins over a later one's
        self.assertEqual(
            problem(self.doc(section(text=""), "not an object")),
            "instructions: section 1: text must be a non-empty string",
        )

    def test_nothing_is_kept_of_a_refused_value(self) -> None:
        # R2: the good sections of a bad value are not picked out.
        with self.assertRaises(instructions.InstructionsError):
            instructions.read_instructions(
                {KEY: self.doc(section("good"), section("Bad"))}
            )


def tool(name: str) -> dict:
    return {"name": name, "inputSchema": {"type": "object", "properties": {}}}


def answer(properties: dict) -> dict:
    return {"type": "object", "title": "Answer", "properties": properties}


# Two functions whose results share a type name with different shapes: no catalog.
CONFLICT = [
    {**tool("first"), "outputSchema": answer({"text": {"type": "string"}})},
    {**tool("second"), "outputSchema": answer({"value": {"type": "integer"}})},
]


class ScanLine(unittest.TestCase):
    """R4: the result line carries "instructions" exactly when the function list was read."""

    def setUp(self) -> None:
        self.real = mcp_http.list_tools
        self.real_generate = service_scan._generate
        service_scan._generate = lambda name, out, catalog, digest: None

    def tearDown(self) -> None:
        mcp_http.list_tools = self.real
        service_scan._generate = self.real_generate

    def line(self, tools: object, meta: dict) -> dict:
        async def list_tools(address):
            if isinstance(tools, Exception):
                raise tools
            return tools, meta

        mcp_http.list_tools = list_tools
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            service_scan.main(["--relay", ADDRESS[0], "--name", "reader", "--registration", ADDRESS[3], "--out", "/nonexistent/si"])  # fmt: skip
        return json.loads(out.getvalue())

    def test_a_scan_that_read_the_list_says_what_was_handed_out(self) -> None:
        good = {"v": 1, "sections": [section()]}
        self.assertIsNone(self.line([tool("ask")], {})["instructions"])
        self.assertEqual(
            self.line([tool("ask")], {KEY: good})["instructions"],
            {"sections": [section()]},
        )
        self.assertEqual(
            self.line([tool("ask")], {KEY: {"v": 2, "sections": []}})["instructions"],
            {"error": "instructions: unsupported version 2"},
        )

    def test_instructions_do_not_change_the_rest_of_the_line(self) -> None:
        plain = self.line([tool("ask")], {})
        for value in ({"v": 1, "sections": [section()]}, {"v": 2}, "junk"):
            with self.subTest(value=value):
                line = self.line([tool("ask")], {KEY: value})
                self.assertIs(line["ok"], True)
                del line["instructions"]
                self.assertEqual(line, {k: v for k, v in plain.items() if k != "instructions"})  # fmt: skip

    def test_an_unusable_function_list_still_reports_the_instructions(self) -> None:
        line = self.line(CONFLICT, {KEY: {"v": 1, "sections": [section()]}})
        self.assertIs(line["ok"], False)
        self.assertEqual(line["digest"], service_scan.UNUSABLE_CONTRACT)
        self.assertEqual(line["instructions"], {"sections": [section()]})

    def test_a_failed_generation_still_reports_the_instructions(self) -> None:
        def broken(name, out, catalog, digest):
            raise service_scan.ScanError("the generator failed: boom")

        service_scan._generate = broken
        line = self.line([tool("ask")], {KEY: "junk"})
        self.assertIs(line["ok"], False)
        self.assertRegex(line["digest"], r"^[0-9a-f]{64}$")
        self.assertEqual(line["instructions"], {"error": "instructions: not an object"})

    def test_an_unread_service_has_no_instructions_key(self) -> None:
        line = self.line(OSError("connection refused"), {})
        self.assertEqual(sorted(line), ["digest", "error", "ok"])


if __name__ == "__main__":
    unittest.main()
