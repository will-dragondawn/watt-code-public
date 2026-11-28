"""F6.1 AC-1/AC-4/AC-5 unit: function list -> catalog -> contract digest (contract.py, standard library only)."""

import copy
import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "packages" / "runtime" / "watt_code_runtime"))

import contract  # noqa: E402

CITATION = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}  # fmt: skip
ANSWER = {
    "title": "Answer",
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "citations": {"type": "array", "items": {"$ref": "#/$defs/Citation"}},
    },
    "required": ["text", "citations"],
    "$defs": {"Citation": CITATION},
}


def tool(name: str, output: dict | None = ANSWER, description: str = "d") -> dict:
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
        "outputSchema": copy.deepcopy(output),
    }


def build(tools: list[dict], description: str = "about") -> dict:
    return contract.build_catalog("reader", description, tools)


class F61ContractUnit(unittest.TestCase):
    def test_the_catalog_has_the_sketch_shape(self):
        catalog = build([tool("ask"), tool("raw", None)])
        self.assertEqual(
            {key: catalog[key] for key in ("v", "service", "description")},
            {"v": 1, "service": "reader", "description": "about"},
        )
        self.assertEqual(
            catalog["functions"][0],
            {
                "name": "ask",
                "tool": "ask",
                "description": "d",
                "request": "AskRequest",
                "response": "Answer",
                "binding": {"kind": "mcp"},
            },
        )
        self.assertIsNone(catalog["functions"][1]["response"])
        # Each function's request and response, and every $defs entry, by name.
        self.assertEqual(
            list(catalog["types"]), ["AskRequest", "Answer", "Citation", "RawRequest"]
        )
        self.assertNotIn("$defs", catalog["types"]["Answer"])

    def test_response_names(self):
        untitled = {key: value for key, value in ANSWER.items() if key != "title"}
        unusable = {**ANSWER, "title": "The Answer"}
        names = [
            build([tool("find_symbol", output)])["functions"][0]["response"]
            for output in (ANSWER, untitled, unusable, None)
        ]
        self.assertEqual(
            names, ["Answer", "FindSymbolResponse", "FindSymbolResponse", None]
        )

    def test_function_names(self):
        catalog = build([tool("get-user.v2", None)])
        self.assertEqual(
            (catalog["functions"][0]["name"], catalog["functions"][0]["tool"]),
            ("get_user_v2", "get-user.v2"),
        )
        self.assertEqual(catalog["functions"][0]["request"], "GetUserV2Request")
        for bad in ("class", "9lives", ""):
            with self.assertRaisesRegex(
                contract.ContractError, "has no usable Python name"
            ):
                build([tool(bad, None)])
        with self.assertRaisesRegex(contract.ContractError, 'both become "a_b"'):
            build([tool("a-b", None), tool("a.b", None)])

    def test_one_name_one_schema(self):
        # Two functions returning the same type share it.
        shared = build([tool("ask"), tool("summarize")])
        self.assertEqual(
            [function["response"] for function in shared["functions"]],
            ["Answer", "Answer"],
        )
        other = {**ANSWER, "properties": {"value": {"type": "integer"}}}
        with self.assertRaisesRegex(
            contract.ContractError,
            'type "Answer" is defined differently by function "ask" and function "other"',
        ):
            build([tool("ask"), tool("other", other)])
        nested = {**ANSWER, "title": "Other", "$defs": {"Citation": {"type": "object"}}}
        with self.assertRaisesRegex(
            contract.ContractError, 'type "Citation" is defined differently'
        ):
            build([tool("ask"), tool("other", nested)])

    def test_the_digest_covers_the_contract_and_nothing_else(self):
        base = contract.digest(build([tool("ask"), tool("raw", None)]))
        self.assertRegex(base, r"^[0-9a-f]{64}$")
        # Not the order of the functions, the service's own description, or the binding.
        self.assertEqual(contract.digest(build([tool("raw", None), tool("ask")])), base)
        self.assertEqual(
            contract.digest(build([tool("ask"), tool("raw", None)], "other words")),
            base,
        )
        rebound = build([tool("ask"), tool("raw", None)])
        rebound["functions"][0]["binding"] = {"kind": "mcp", "extra": 1}
        self.assertEqual(contract.digest(rebound), base)
        # A function's description, a field, a new function: each is the contract.
        changed = (
            [tool("ask", description="new words"), tool("raw", None)],
            [tool("ask"), tool("raw", None), tool("more", None)],
            [tool("ask", {**ANSWER, "required": ["text"]}), tool("raw", None)],
        )
        digests = {contract.digest(build(tools)) for tools in changed}
        self.assertEqual(len(digests | {base}), 4)


if __name__ == "__main__":
    unittest.main()
