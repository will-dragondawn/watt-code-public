"""F6.1 (service-use) AC-1 to AC-6 on the target DSH.

One helper process per scenario (helpers/f61-target-dsh.mts): the real host and
preset plugins, real runtimes on the runtime environment built from the lock
file, the target's MockAdapter as the model, and the test service
(tests/support/mock_service.py) on a local port. The browser half of AC-5 is a
manual walk with screenshots, recorded on the acceptance task.
"""

import json
import re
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
HELPER = HELPERS / "f61-target-dsh.mts"
MOCK = ROOT / "tests" / "support" / "mock_service.py"
SKETCH = (ROOT / "tests" / "acceptance" / "sketches" / "service-use.md").read_text()
PROMPT_SECTION = re.search(
    r"```\n(svc\nServices registered.*?)\n```", SKETCH, re.S
).group(1)
INFO = "🔵 [INFO] "
STALE_LINE = (
    'The contract of service "reader" has changed since this runtime was created; '
    "its functions and types here are out of date. "
    "Tell the user to switch this session to a new runtime."
)
DIGEST = re.compile(r"[0-9a-f]{64}")
# The write rules leave temporary directories writable, so the homes live elsewhere.
HOMES = Path.home() / ".cache" / "watt-code" / "test-homes"

ASK = '''# from svc.reader import ask, AskRequest, Answer
async def ask(request: AskRequest) -> Answer:
    """Answer a question about the code.
    Reads the files in scope first."""

class AskRequest(BaseModel):
    question: str = Field(description="What to find out.")
    scope: Scope | None = Field(description="Where to look.")

class Answer(BaseModel):
    text: str = Field(description="The answer.")
    citations: list[Citation]'''
ANSWER = """# from svc.reader import Answer
class Answer(BaseModel):
    text: str = Field(description="The answer.")
    citations: list[Citation]"""
CITATION = """

class Citation(BaseModel):
    path: str
    line: int = Field(ge=1)"""
# Each level's short form, then what detail=True gives.
HELP = {
    "svc.help()": "# namespaces\nreader",
    "svc.help(detail=True)": "# namespaces\nreader\n"
    "    A mock service for tests.\n    It answers questions about code.",
    'svc.help("reader")': "# svc.reader\nask\nsummarize\nraw\nfail\nneeds_input",
    'svc.help("reader", detail=True)': '''# svc.reader
async def ask(request: AskRequest) -> Answer:
    """Answer a question about the code.
    Reads the files in scope first."""

async def summarize(request: SummarizeRequest) -> Answer:
    """Summarize one file."""

async def raw(request: RawRequest) -> str:
    """Echo the text back."""

async def fail(request: FailRequest) -> str:
    """Always fails."""

async def needs_input(request: NeedsInputRequest) -> str:
    """Asks the client for more input."""''',
    'svc.help("reader.ask")': ASK,
    'svc.help("reader.ask", detail=True)': ASK
    + """

class Scope(BaseModel):
    paths: list[str] = Field(description="Files or directories to read.")
    depth: int | None = Field(description="How many levels to follow.")"""
    + CITATION,
    'svc.help("reader.Answer")': ANSWER,
    'svc.help("reader.Answer", detail=True)': ANSWER + CITATION,
    'svc.help("nope")': '# "nope" is not a namespace, function or type. svc.help() lists the namespaces.',
}


def skip_reason() -> "str | None":
    reason = f1_env.skip_reason()
    if reason is not None:
        return reason
    if shutil.which("uv") is None:
        return "uv is required to build the runtime environment"
    return None


def run(name: str) -> dict:
    HOMES.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="f61-", dir=HOMES))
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


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F61Ac1Call(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("call")

    def test_registering_scans_the_service(self):
        (added,) = self.r["added"]
        self.assertTrue(added["ok"], added)
        scan = added["value"]["services"][0]["scan"]
        self.assertEqual(
            (scan["ok"], scan["functions"], scan["title"], scan["version"]),
            (True, 5, "Mock Service", "0.3.1"),
        )
        self.assertRegex(scan["digest"], DIGEST)

    def test_calls_return_typed_instances(self):
        # Answer, nested Citation, str without an output schema, one type for two functions.
        self.assertEqual(
            self.r["tools"][0],
            f"{INFO}[True, True, True, True, 'answer to q', 'raw: t']",
        )

    def test_gather_runs_the_calls_in_parallel(self):
        seconds, texts = json.loads(
            self.r["tools"][1].removeprefix(INFO).replace("'", '"')
        )
        self.assertEqual(texts, [f"answer to {i}" for i in range(4)])
        # Four calls of 0.5 s each: well under the 2 s they take one after another.
        self.assertLess(seconds, 1.5)
        self.assertGreaterEqual(seconds, 0.5)

    def test_a_second_await_cell_works(self):
        self.assertEqual(self.r["tools"][2], f"{INFO}answer to second cell")

    def test_the_runtime_records_what_was_injected(self):
        (service,) = self.r["manifest"]["services"]
        digest = self.r["registered"][0]["scan"]["digest"]
        self.assertEqual(service["name"], "reader")
        self.assertEqual(service["digest"], digest)
        self.assertTrue(service["path"].endswith(f"/reader/{digest}-g1"))

    def test_an_unchanged_contract_is_not_generated_again(self):
        # AC-4: a rescan and a second runtime reuse the one directory, untouched.
        self.assertTrue(self.r["sameFile"])
        self.assertEqual(len(self.r["generated"]), 1)
        # service-relay: each manifest names its own runtime; the services are the same.
        self.assertEqual(
            self.r["secondManifest"]["services"], self.r["manifest"]["services"]
        )
        self.assertEqual(
            self.r["rescanned"][0]["scan"]["digest"],
            self.r["registered"][0]["scan"]["digest"],
        )
        self.assertEqual(self.r["stale"], [[], []])


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F61Ac2Help(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("help")
        cls.none = run("noservice")

    def test_each_form_is_the_golden_text(self):
        for form, text in zip(self.r["forms"], self.r["withService"]):
            self.assertEqual(text, INFO + HELP[form], form)

    def test_a_small_size_keeps_the_signature(self):
        # The same call cut by show_to_llm at 200 bytes still starts with the signature.
        cut = self.r["withService"][len(self.r["forms"])].removeprefix(INFO)
        self.assertTrue(
            cut.startswith(
                "# from svc.reader import ask, AskRequest, Answer\n"
                "async def ask(request: AskRequest) -> Answer:\n"
            ),
            cut,
        )
        self.assertIn("[truncated by show_to_llm: 200 of", cut)

    def test_nested_types_come_nearest_first_and_once(self):
        text = HELP['svc.help("reader.ask", detail=True)']
        order = [text.index(f"class {name}(") for name in ("AskRequest", "Answer", "Scope", "Citation")]  # fmt: skip
        self.assertEqual(order, sorted(order))
        for name in ("Scope", "Citation"):
            self.assertEqual(text.count(f"class {name}("), 1)
            self.assertNotIn(f"class {name}(", HELP['svc.help("reader.ask")'])

    def test_svc_exists_without_services(self):
        self.assertEqual(
            self.none["tools"][0],
            f"{INFO}['No services are registered.', 'svc', ['ToolError', 'help']]",
        )
        manifest = self.none["manifest"]
        self.assertEqual((manifest["v"], manifest["services"]), (2, []))
        self.assertRegex(manifest["runtimeId"], r"^rt1_")


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F61Ac3Errors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("errors")
        cls.tools = cls.r["tools"]

    def test_a_service_error_is_a_tool_error_with_the_service_words(self):
        self.assertEqual(
            self.tools[0], "svc.ToolError: reader.fail: failed on purpose: why"
        )

    def test_the_model_can_catch_it(self):
        self.assertEqual(self.tools[1], f"{INFO}caught")

    def test_a_bad_request_is_pydantics_own_error(self):
        self.assertIn("1 validation error for AskRequest", self.tools[2])
        self.assertIn("question\n  Field required", self.tools[2])
        self.assertNotIn("ToolError", self.tools[2])

    def test_a_dict_is_a_type_error_and_nothing_is_sent(self):
        self.assertEqual(
            self.tools[3], "TypeError: reader.ask() takes an AskRequest, not dict"
        )

    def test_a_result_that_does_not_validate_names_the_field_only(self):
        self.assertEqual(
            self.tools[5], "svc.ToolError: reader.ask: citations: Field required"
        )

    def test_a_timeout_is_a_timeout_and_the_cell_returns(self):
        self.assertTrue(self.tools[6].endswith("\nTimeoutError"), self.tools[6])
        self.assertNotIn("ToolError", self.tools[6])
        self.assertLess(self.r["timeoutMs"], 3000)

    def test_a_stopped_service_is_a_tool_error_with_the_client_words(self):
        # service-relay R4: the relay answers an unreachable service with its own fixed text.
        self.assertEqual(
            self.tools[7], "svc.ToolError: reader.ask: cannot reach the service"
        )

    def test_nothing_is_blamed_on_the_contract(self):
        self.assertFalse(self.r["staleLineSeen"])
        self.assertEqual(self.r["stale"], [])

    def test_invariant_1_a_returned_value_reaches_the_model_only_when_shown(self):
        # The sentinel is in every returned value: a normal return (c5) and a
        # result that does not validate (c6). Neither path may carry it.
        self.assertEqual(self.tools[4], f"{INFO}Answer")
        self.assertFalse(self.r["secretSeen"])


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F61Ac4Stale(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("stale")
        cls.tools = cls.r["tools"]

    def test_the_failed_call_says_the_contract_changed(self):
        self.assertEqual(
            self.tools[1],
            "svc.ToolError: reader.ask: invalid arguments: language: Field required\n"
            + STALE_LINE,
        )

    def test_the_host_rescans_and_marks_the_runtime(self):
        self.assertNotEqual(self.r["digestAfter"], self.r["digestBefore"])
        self.assertEqual(self.r["staleAfterChange"], ["reader"])

    def test_the_runtime_keeps_running(self):
        self.assertEqual(self.r["aliveAfterChange"], ["in-use", "idle"])
        self.assertEqual(self.tools[2], f"{INFO}answer to q")

    def test_a_new_or_removed_service_also_marks_it(self):
        self.assertEqual(self.r["withSecond"], ["reader", "second"])
        self.assertEqual(self.r["withoutSecond"], ["reader"])

    def test_a_new_runtime_has_the_new_contract_and_no_mark(self):
        self.assertEqual(self.tools[0], f"{INFO}['question', 'scope']")
        self.assertEqual(self.tools[3], f"{INFO}['language', 'question', 'scope']")
        self.assertEqual(self.r["freshManifestDigest"], self.r["digestAfter"])
        states = {label: (state, stale) for label, state, stale in self.r["runtimesAfterSwitch"]}  # fmt: skip
        # The old one was abandoned by the switch: dead runtimes are never marked.
        self.assertEqual(states["old"], ("dead", []))
        self.assertEqual(states["fresh"], ("in-use", []))

    def test_the_stale_notice_is_not_a_message_in_the_session(self):
        # AC-6: the rescan, a new service and its removal each change the mark,
        # and none of them adds a message to the session.
        self.assertEqual(self.r["userEventsAdded"], 0)
        self.assertFalse(self.r["staleTextInUserEvents"])


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F61Ac5Register(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("register")

    def test_bad_names_and_addresses_are_refused_with_the_reason(self):
        refused = self.r["refused"]
        for reply in refused.values():
            self.assertEqual((reply["ok"], reply["code"]), (False, "BAD_REQUEST"))
        self.assertIn("starts with a lowercase letter", refused["upper"]["message"])
        self.assertIn("starts with a lowercase letter", refused["digit"]["message"])
        self.assertIn("Python keyword", refused["keyword"]["message"])
        self.assertIn("svc.help", refused["help"]["message"])
        self.assertIn("http:// or https://", refused["scheme"]["message"])
        self.assertIn("not a URL", refused["notUrl"]["message"])
        self.assertIn("already registered", self.r["duplicate"]["message"])

    def test_one_failing_service_does_not_touch_the_others(self):
        scans = {item["name"]: item["scan"] for item in self.r["listed"]}
        self.assertEqual(set(scans), {"reader", "dead", "kw", "cf"})
        self.assertEqual((scans["reader"]["ok"], scans["reader"]["functions"]), (True, 5))  # fmt: skip
        # service-relay R4: the relay answers an unreachable service with its own fixed text.
        self.assertEqual(
            scans["dead"]["error"],
            "cannot read the service: cannot reach the service",
        )
        self.assertEqual(scans["kw"]["error"], 'function "class" has no usable Python name')  # fmt: skip
        self.assertEqual(
            scans["cf"]["error"],
            'type "Answer" is defined differently by function "first" and function "second"',
        )

    def test_remove_and_refresh(self):
        self.assertEqual(self.r["removed"], ["reader", "kw", "cf"])
        self.assertEqual(self.r["rescanned"], [["reader", True], ["kw", False], ["cf", False]])  # fmt: skip
        self.assertEqual(self.r["injected"], ["reader"])


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class F61Ac6Invariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("invariants")
        cls.none = run("noservice")
        cls.upgrade = run("upgrade")

    def test_invariant_2_the_environment_is_still_the_dsh_scrub(self):
        report = json.loads(self.r["tools"][0].removeprefix(INFO))
        self.assertEqual(report["markers"]["F61_PLAIN_MARKER"], "f61-plain")
        for name in ("F61_FAKE_API_KEY", "F61_FAKE_ACCESS_TOKEN", "DSH_F61_MARKER"):
            self.assertIsNone(report["markers"][name], name)
        self.assertEqual((report["extra"], report["missing"]), ([], []))
        self.assertEqual(report["shell"], ["F61_PLAIN_MARKER"])

    def test_the_manifest_holds_five_fields_per_service(self):
        # service-relay: no address; the relay socket and the registration instead.
        self.assertEqual(set(self.r["manifest"]), {"v", "runtimeId", "services"})
        for service in self.r["manifest"]["services"]:
            self.assertEqual(
                set(service), {"name", "registrationId", "relay", "digest", "path"}
            )

    def test_a_cell_cannot_write_the_manifest_or_the_generated_module(self):
        self.assertEqual(
            json.loads(self.r["tools"][1].removeprefix(INFO)),
            {"manifest": "PermissionError", "module": "PermissionError"},
        )
        self.assertEqual(self.r["unchanged"], [True, True])

    def test_the_scan_process_can_write_only_the_service_root(self):
        scan = self.r["scanLike"]
        shutil.rmtree(self.r["outside"], ignore_errors=True)
        self.assertEqual(scan["enforcement"], "full")
        self.assertEqual((scan["inside"], scan["outside"]), (True, False))
        self.assertEqual(scan["stdout"], "PermissionError")

    def test_the_model_sees_four_tools_and_the_fixed_paragraph(self):
        tools = ["complete", "execute_code", "give_up", "wait"]
        self.assertEqual(self.r["toolNames"], tools)
        self.assertEqual(self.none["toolNames"], tools)
        # The same paragraph with and without a registered service.
        for system in (self.none["system"], json.loads(self.r["requestText"])["messages"][0]["content"][0]["text"]):  # fmt: skip
            self.assertEqual(system.count(PROMPT_SECTION), 1)
        self.assertNotIn("reader", self.r["requestText"].replace("svc.reader", ""))

    def test_a_v2_registry_keeps_its_records_and_bindings(self):
        upgrade = self.upgrade
        self.assertTrue(upgrade["storedV2"])
        self.assertEqual(upgrade["oldRuntime"]["state"], "dead")
        self.assertEqual(upgrade["oldRuntime"]["staleServices"], [])
        # runtime-quick-bind R7: a stop queues no notice, so only the first
        # selection's notice survives the upgrade.
        self.assertEqual(upgrade["oldBinding"], ["selected"])
        self.assertEqual(upgrade["services"], [])


if __name__ == "__main__":
    unittest.main()
