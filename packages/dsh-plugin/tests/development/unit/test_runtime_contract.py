"""The v2 boundary: strict registry, notice, management and outcome schemas.

The four boundary modules are compiled with the target TypeScript compiler into
a temporary directory and exercised through Node, so the checks need neither a
build artifact in the tree nor a running target host. Without
WATT_CODE_TARGET_DSH (or without tsc/node) the check is skipped like any other
missing external dependency.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[5]
PLUGIN = ROOT / "packages" / "dsh-plugin"
SRC = PLUGIN / "src"
PROBE = Path(__file__).resolve().parent / "helpers" / "contract_probe.mjs"
MODULES = (
    "runtime-protocol.ts",
    "runtime-registry.ts",
    "runtime-notice.ts",
    "remote-descriptor.ts",
)
TARGET = os.environ.get("WATT_CODE_TARGET_DSH")


def _compiler() -> Path | None:
    if not TARGET:
        return None
    compiler = Path(TARGET) / "node_modules" / ".bin" / "tsc"
    return compiler if compiler.is_file() else None


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class RuntimeContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = _compiler()
        if compiler is None:
            raise unittest.SkipTest("WATT_CODE_TARGET_DSH does not provide tsc")
        cls._temporary = tempfile.TemporaryDirectory()
        dist = Path(cls._temporary.name)
        types = Path(TARGET) / "node_modules" / "@types"
        build = subprocess.run(
            [
                str(compiler),
                *[str(SRC / module) for module in MODULES],
                "--outDir",
                str(dist),
                "--rootDir",
                str(SRC),
                "--module",
                "ES2022",
                "--target",
                "ES2022",
                "--moduleResolution",
                "Bundler",
                "--strict",
                "--noUncheckedIndexedAccess",
                "--skipLibCheck",
                "--lib",
                "ES2022",
                "--types",
                "node",
                "--typeRoots",
                str(types),
            ],
            # tsc would otherwise leave node-compile-cache in TMPDIR.
            env={**os.environ, "NODE_DISABLE_COMPILE_CACHE": "1"},
            capture_output=True,
            text=True,
            timeout=180,
        )
        if build.returncode != 0:
            raise AssertionError(
                f"tsc rejected the boundary modules:\n{build.stdout}\n{build.stderr}"
            )
        probe = subprocess.run(
            ["node", str(PROBE)],
            env={**os.environ, "F15_CONTRACT_DIST": str(dist)},
            capture_output=True,
            text=True,
            timeout=120,
        )
        if probe.returncode != 0:
            raise AssertionError(
                f"contract probe failed:\n{probe.stdout}\n{probe.stderr}"
            )
        cls.result = json.loads(probe.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls._temporary.cleanup()

    def accepted(self, value, label):
        self.assertEqual(value, "accepted", f"{label}: {value}")

    def rejected(self, value, fragment, label):
        self.assertIsInstance(value, str, label)
        self.assertNotEqual(value, "accepted", label)
        self.assertIn(fragment, value, label)

    def test_the_v2_registry_round_trips_and_rejects_bad_records(self):
        registry = self.result["registry"]
        self.accepted(registry["valid"], "valid registry")
        self.assertIsNone(registry["nullBinding"])
        self.rejected(
            registry["duplicateBinding"], "more than one session", "duplicate binding"
        )
        self.rejected(registry["version1"], "unsupported version", "v1 registry")
        self.rejected(
            registry["unknownField"], "unknown field", "unknown registry field"
        )
        self.rejected(
            registry["unknownState"], "state is unknown", "unknown lifecycle state"
        )
        self.rejected(registry["badProcess"], "startUsec", "bad process identity")
        self.rejected(
            registry["unregisteredBinding"],
            "unregistered runtime",
            "unregistered binding",
        )
        self.rejected(
            registry["v1Notice"], "unsupported version", "v1 notice inside a registry"
        )

    def test_notices_are_v2_fixed_texts_with_bounded_bytes(self):
        notice = self.result["notice"]
        self.assertTrue(notice["header"])
        self.assertEqual(notice["source"], "watt-code-runtime-notice-v2")
        self.assertLessEqual(notice["bytes"], 1024)
        self.assertEqual(
            notice["roundTrip"], "rn1_12345678-1234-4123-8123-123456789abc"
        )
        self.assertIn("A new runtime was selected", notice["texts"]["selected"])
        self.assertIn("Switched to a new runtime", notice["texts"]["switched"])
        self.assertIn("The previous runtime died", notice["texts"]["crashed"])
        # runtime-quick-bind R7: a notice that reports no variable state parses
        # (null), and an unknown value is still refused.
        self.assertIsNone(notice["nullVariables"]["variables"])
        self.assertIn("unknown", notice["badVariables"]["error"])
        self.assertIn("The previous runtime was stopped", notice["texts"]["stopped"])
        self.rejected(notice["version1"], "unsupported version", "v1 notice")
        self.rejected(notice["unknownReason"], "reason is unknown", "old notice reason")
        self.rejected(
            notice["variables"], "variables is unknown", "old variables value"
        )
        self.accepted(notice["nullCurrent"], "notice with a null current runtime")

    def test_management_requests_are_create_select_stop_only(self):
        management = self.result["management"]
        self.accepted(management["list"], "list")
        self.accepted(management["create"], "create")
        self.accepted(management["select"], "select")
        self.accepted(management["selectNullExpected"], "first selection")
        self.accepted(management["stop"], "stop")
        self.rejected(
            management["createWithoutSession"],
            "missing field",
            "create without session",
        )
        self.rejected(
            management["selectWithoutConfirm"],
            "missing field",
            "select without confirmation",
        )
        self.rejected(
            management["selectBadConfirm"],
            "discardConfirmed",
            "non-boolean confirmation",
        )
        self.rejected(
            management["restart"], "method is unknown", "removed restart method"
        )

    def test_management_reply_codes_and_values_are_strict(self):
        replies = self.result["replies"]
        self.accepted(replies["list"], "list reply")
        self.accepted(replies["null"], "null reply")
        self.accepted(replies["newCodes"], "new error codes")
        self.rejected(replies["unknownCode"], "code is unknown", "unknown error code")
        self.rejected(
            replies["badSummary"], "state is unknown", "summary with a v1 state"
        )

    def test_runtime_summaries_carry_lifecycle_and_availability(self):
        summary = self.result["summary"]
        self.accepted(summary["ok"], "runtime summary")
        self.rejected(
            summary["badAvailability"], "availability is unknown", "bad availability"
        )
        self.accepted(summary["deadNullState"], "dead runtime without availability")

    def test_cell_outcomes_are_the_v2_kinds(self):
        cell = self.result["cell"]
        self.accepted(cell["accepted"], "simple outcomes")
        self.assertEqual(cell["modelError"], "model_error")
        self.assertEqual(cell["internalError"], "internal_error")
        self.rejected(cell["stopped"], "kind is unknown", "removed stopped outcome")
        self.rejected(cell["rebuilt"], "kind is unknown", "removed rebuilt outcome")

    def test_selection_changes_are_strict(self):
        selection = self.result["selection"]
        self.accepted(selection["valid"], "selection change")
        self.rejected(
            selection["badVersion"], "unsupported version", "selection change version"
        )
        self.rejected(
            selection["badSession"],
            "sessionId is malformed",
            "selection change session",
        )
        self.rejected(selection["badCurrent"], "malformed", "selection change current")

    def test_the_domain_is_watt_code_runtime_version_2(self):
        domain = self.result["domain"]
        self.assertEqual(domain["name"], "watt_code_runtime")
        self.assertEqual(domain["version"], 2)

    def test_the_remote_descriptor_keeps_its_identity_and_new_codec(self):
        descriptor = self.result["descriptor"]
        self.assertEqual(
            descriptor["id"], "watt-code-dsh-plugin#wattCodeRuntime/manage"
        )
        self.assertEqual(descriptor["namespace"], "wattCodeRuntime")
        self.assertEqual(descriptor["method"], "manage")
        self.assertEqual(descriptor["service"], "wattCodeRuntimeRpc")
        self.rejected(
            descriptor["rejectsV1Select"],
            "missing field",
            "v1 select through the codec",
        )
        self.accepted(descriptor["acceptsV2Select"], "v2 select through the codec")


if __name__ == "__main__":
    unittest.main()
