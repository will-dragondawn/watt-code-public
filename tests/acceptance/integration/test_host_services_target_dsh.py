"""host-services AC-1..AC-5 on the target DSH: a test plugin offers `probe`; Add, call, Remove, dispose, v4 registry, stale."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

HELPERS = Path(__file__).resolve().parents[0] / "helpers"
sys.path.insert(0, str(HELPERS))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import f1_env  # noqa: E402
import runtime_env  # noqa: E402

ROOT = f1_env.ROOT
HELPER = HELPERS / "hs-target-dsh.mts"
MOCK = ROOT / "tests" / "support" / "mock_service.py"
HOMES = Path.home() / ".cache" / "watt-code" / "test-homes"
NOT_PROVIDED = 'service "probe" is not provided by any plugin'


def skip_reason() -> "str | None":
    reason = f1_env.skip_reason()
    if reason is not None:
        return reason
    if shutil.which("uv") is None:
        return "uv is required to build the runtime environment"
    return None


def run(name: str) -> dict:
    HOMES.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="hs-", dir=HOMES))
    try:
        return f1_env.run_scenario(
            name,
            helper_source=HELPER,
            timeout=300,
            extra_env={
                "DSH_HOME": str(home),
                "F1_PYTHON": str(runtime_env.ensure(str(f1_env.PINNED_PYTHON))),
                "F61_MOCK": str(MOCK),
                "F61_MOCK_PYTHON": str(
                    runtime_env.ensure(
                        str(f1_env.PINNED_PYTHON), runtime_env.TEST_SERVICE_LOCK
                    )
                ),
            },
        )
    finally:
        f1_env._stop_leftovers(home)
        shutil.rmtree(home, ignore_errors=True)


def shown(cell: list) -> str:
    """The text a cell showed, without the show_to_llm marker; the cell must have finished."""
    outcome, text = cell
    assert outcome == "ok", cell
    return text.removeprefix("\N{LARGE BLUE CIRCLE} [INFO] ")


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class HostServicesAc1Add(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac1")

    def test_r2_the_offer_is_listed_before_add(self):
        self.assertEqual(self.r["before"]["services"], [])
        self.assertEqual(
            self.r["before"]["offers"],
            [
                {
                    "name": "probe",
                    "description": "A probe host service for the host-services tests.",
                }
            ],  # fmt: skip
        )

    def test_r3_add_registers_a_host_record_and_scans_it(self):
        (service,) = self.r["added"]["services"]
        self.assertEqual((service["name"], service["kind"]), ("probe", "host"))
        self.assertNotIn("url", service)
        self.assertTrue(service["scan"]["ok"])
        self.assertEqual(service["scan"]["functions"], 2)
        self.assertEqual(self.r["added"]["offers"], [])
        self.assertEqual(self.r["manifest"], ["probe"])

    def test_r6_r7_execute_code_gets_a_typed_result_and_the_handler_the_session(self):
        # Sketch check 1: the generated function and types follow the schemas.
        self.assertEqual(
            self.r["tools"],
            [
                "\N{LARGE BLUE CIRCLE} [INFO] ['Echoed', True, 'hello', 'hs-ac1', ['text']]"
            ],
        )
        self.assertEqual(self.r["callSessions"], [self.r["sessionId"]])

    def test_r10_the_registration_survives_a_restart(self):
        (before,) = self.r["added"]["services"]
        (after,) = self.r["afterRestart"]["services"]
        self.assertEqual(
            (after["kind"], after["registrationId"]), ("host", before["registrationId"])
        )
        self.assertEqual(self.r["afterRestart"]["offers"], [])
        self.assertEqual(self.r["restartManifest"], ["probe"])
        self.assertEqual(shown(self.r["restartCall"]), "['again', 'hs-ac1-restart']")


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class HostServicesAc2OfferAddRemove(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac2")

    def test_r2_offered_only_is_not_in_a_runtime(self):
        self.assertEqual(shown(self.r["offeredOnly"]), "[False, False]")
        self.assertEqual(self.r["offeredOnlyManifest"], [])

    def test_r3_added_is_in_a_new_runtime_and_its_help(self):
        self.assertEqual(shown(self.r["addedRuntime"]), "[True, True]")

    def test_r4_remove(self):
        self.assertEqual(self.r["removed"]["services"], [])
        self.assertEqual([offer["name"] for offer in self.r["removed"]["offers"]], ["probe"])  # fmt: skip
        self.assertEqual(shown(self.r["afterRemoveRuntime"]), "False")
        self.assertEqual(
            shown(self.r["liveCall"]),
            'svc.ToolError: probe.echo: service "probe" is not registered',
        )


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class HostServicesAc3Dispose(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac3")

    def test_r11_a_disposed_offer_is_not_addable(self):
        self.assertEqual(self.r["offersAfterDispose"], [])

    def test_r5_scan_and_calls_say_not_provided(self):
        scan = self.r["scanAfterDispose"]
        self.assertFalse(scan["ok"])
        self.assertIn(NOT_PROVIDED, scan["error"])
        text = shown(self.r["callAfterDispose"])
        self.assertTrue(text.startswith("['error', "), text)
        self.assertIn(NOT_PROVIDED, text)

    def test_r5_the_same_registration_works_once_the_plugin_is_back(self):
        self.assertTrue(self.r["registrationSame"])
        self.assertEqual(shown(self.r["callAfterReload"]), "['ok', 'x']")

    def test_sketch_check_2_the_offering_plugin_unloads_with_the_host(self):
        self.assertTrue(self.r["hostGone"])
        # cordis FiberState: 2 = loaded, 0 = waiting for its injected service.
        self.assertEqual(self.r["probeStates"], [2, 0])


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class HostServicesAc4Registry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac4")

    def test_the_fixture_is_a_v4_registry(self):
        registry = self.r["wroteV4"]["global"]
        self.assertEqual(registry["v"], 4)
        self.assertEqual(
            sorted(registry["services"]["reader"]),
            ["addedAt", "headers", "name", "registrationId", "scan", "url", "v"],
        )
        self.assertEqual(len(registry["runtimes"]), 1)

    def test_r10_a_v4_registry_is_read_as_v5_and_its_runtime_still_calls(self):
        (reader,) = self.r["readV4"]["services"]
        old = self.r["wroteV4"]["global"]["services"]["reader"]
        self.assertEqual(
            (reader["kind"], reader["registrationId"], reader["url"]),
            ("url", old["registrationId"], old["url"]),
        )
        self.assertEqual(self.r["runtimeServices"], [])
        self.assertEqual(shown(self.r["oldRuntimeCall"]), "answer to still there")

    def test_r2_r3_a_url_service_shadows_a_same_named_offer(self):
        self.assertEqual([offer["name"] for offer in self.r["readV4"]["offers"]], ["probe"])  # fmt: skip
        self.assertEqual(
            (self.r["addShadowed"]["ok"], self.r["addShadowed"]["message"]),
            (False, 'a service named "reader" is already registered'),
        )

    def test_r1_names_meeting_in_python_register_and_fail_the_scan(self):
        scan = self.r["pairAdded"]
        self.assertFalse(scan["ok"])
        self.assertIn('both become "send_msg"', scan["error"])

    def test_r10_written_as_v5_and_opened_again(self):
        self.assertEqual(self.r["writtenVersion"], 9)  # service-instructions-prompt R14
        self.assertEqual(
            [(item["name"], item["kind"]) for item in self.r["reopened"]["services"]],
            [("reader", "url"), ("probe", "host")],
        )
        self.assertEqual(shown(self.r["newRuntime"]), "[True, 'both']")


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class HostServicesAc5Stale(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("ac5")

    def test_r11_a_changed_offer_marks_the_runtime_stale_after_refresh(self):
        self.assertEqual(self.r["staleBefore"], [])
        # Offer changes scan nothing and change no runtime by themselves.
        self.assertEqual(self.r["staleBeforeRefresh"], [])
        self.assertEqual((self.r["functionsBefore"], self.r["functionsAfter"]), (2, 3))
        self.assertEqual(self.r["staleAfterRefresh"], ["probe"])


if __name__ == "__main__":
    unittest.main()
