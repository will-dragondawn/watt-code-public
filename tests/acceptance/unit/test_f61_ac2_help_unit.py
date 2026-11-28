"""F6.1 AC-2 unit: svc.help from a catalog (standard library only; the real service is in the integration test)."""

import sys
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "packages" / "runtime" / "watt_code_runtime"))

import contract  # noqa: E402
import service_client  # noqa: E402


def ref(name: str) -> dict:
    return {"$ref": f"#/$defs/{name}"}


LEAF = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 0, "maximum": 9}}}  # fmt: skip
TOOLS = [
    {
        "name": "walk",
        "description": "Walk the tree.\nSecond line.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": 'A "path"', "pattern": "^/"},
                "mode": {"enum": ["fast", "full"]},
                "left": {"anyOf": [ref("Left"), {"type": "null"}]},
                "tags": {"type": "object", "additionalProperties": {"type": "string"}},
                "any": {},
            },
            "required": ["root", "mode"],
            "$defs": {
                "Left": {"type": "object", "properties": {"leaf": ref("Leaf")}},
                "Leaf": LEAF,
            },
        },
        "outputSchema": {
            "title": "Tree",
            "description": "A tree.",
            "type": "object",
            "properties": {
                "right": ref("Right"),
                "leaves": {"type": "array", "items": ref("Leaf")},
            },
            "required": ["right", "leaves"],
            "$defs": {
                "Right": {"type": "object", "properties": {"leaf": ref("Leaf")}},
                "Leaf": LEAF,
            },
        },
    },
    {
        "name": "ping",
        "description": "",
        "inputSchema": {"type": "object"},
        "outputSchema": None,
    },  # fmt: skip
]

WALK = '''# from svc.tree import walk, WalkRequest, Tree
async def walk(request: WalkRequest) -> Tree:
    """Walk the tree.
    Second line."""

class WalkRequest(BaseModel):
    root: str = Field(description="A \\"path\\"", pattern=r"^/")
    mode: Literal['fast', 'full']
    left: Left | None
    tags: dict[str, str] | None
    any: Any | None

class Tree(BaseModel):
    """A tree."""
    right: Right
    leaves: list[Leaf]

class Left(BaseModel):
    leaf: Leaf | None

class Right(BaseModel):
    leaf: Leaf | None

class Leaf(BaseModel):
    n: int | None = Field(ge=0, le=9)'''


class F61HelpUnit(unittest.TestCase):
    def setUp(self):
        self.addCleanup(service_client._catalogs.clear)
        service_client._catalogs.clear()

    def register(self):
        service_client._catalogs["tree"] = contract.build_catalog(
            "tree", "Trees.\nMore words.", TOOLS
        )
        service_client._catalogs["bare"] = contract.build_catalog("bare", "", TOOLS[1:])
        old_allowed = service_client._allowed
        self.addCleanup(setattr, service_client, "_allowed", old_allowed)
        service_client._allowed = frozenset(service_client._catalogs)

    def test_without_services(self):
        self.assertEqual(service_client.help(), "No services are registered.")
        self.assertEqual(
            service_client.help("tree"),
            '# "tree" is not a namespace, function or type. svc.help() lists the namespaces.',
        )

    def test_namespaces_names_then_descriptions(self):
        self.register()
        self.assertEqual(service_client.help(), "# namespaces\ntree\nbare")
        self.assertEqual(
            service_client.help(detail=True),
            "# namespaces\ntree\n    Trees.\n    More words.\nbare",
        )

    def test_a_namespace_function_names_then_stubs(self):
        self.register()
        self.assertEqual(service_client.help("tree"), "# svc.tree\nwalk\nping")
        self.assertEqual(
            service_client.help("tree", detail=True),
            "# svc.tree\n"
            "async def walk(request: WalkRequest) -> Tree:\n"
            '    """Walk the tree.\n    Second line."""\n\n'
            "async def ping(request: PingRequest) -> str: ...",
        )

    def test_a_function_then_its_types_nearest_first_each_once(self):
        self.register()
        text = service_client.help("tree.walk", detail=True)
        self.assertEqual(text, WALK)
        # Leaf is reached through Left, Right and Tree: printed once, after them.
        self.assertEqual(text.count("class Leaf("), 1)
        # The signature survives a cut at 200 bytes.
        self.assertIn(
            "async def walk(request: WalkRequest) -> Tree:",
            text.encode()[:200].decode(),
        )

    def test_the_default_leaves_the_nested_types_out(self):
        self.register()
        text = service_client.help("tree.walk")
        self.assertEqual(text, WALK[: WALK.index("\n\nclass Left(")])
        self.assertEqual(
            service_client.help("tree.ping"),
            "# from svc.tree import ping, PingRequest\n"
            "async def ping(request: PingRequest) -> str: ...\n\n"
            "class PingRequest(BaseModel):\n    ...",
        )

    def test_a_type(self):
        self.register()
        self.assertEqual(
            service_client.help("tree.Left", detail=True),
            "# from svc.tree import Left\n"
            "class Left(BaseModel):\n    leaf: Leaf | None\n\n"
            "class Leaf(BaseModel):\n    n: int | None = Field(ge=0, le=9)",
        )
        self.assertEqual(
            service_client.help("tree.Left"),
            "# from svc.tree import Left\nclass Left(BaseModel):\n    leaf: Leaf | None",
        )

    def test_an_unknown_name_is_one_line_never_an_exception(self):
        self.register()
        for name in ("nope", "tree.nope", "tree.walk.more", "", 7):
            self.assertEqual(
                service_client.help(name),
                f'# "{name}" is not a namespace, function or type. svc.help() lists the namespaces.',
            )


if __name__ == "__main__":
    unittest.main()
