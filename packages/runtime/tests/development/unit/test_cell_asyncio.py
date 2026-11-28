"""Cells may use top-level await; asyncio work never outlives its cell.

A cell containing await runs under asyncio.run: show_to_llm from tasks lands in
that cell, top-level names persist, tasks still pending at the end are
cancelled (their later output can never reach another cell), and an interrupt
during an await ends the cell as interrupted while the runtime keeps going.
"""

import sys
import time
import unittest
from pathlib import Path

PARALLEL = True

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[2] / "watt_code_runtime"
sys.path.insert(0, str(RUNTIME))
sys.path.insert(0, str(HERE))

import cell as runtime_cell  # noqa: E402
import test_server_protocol as protocol  # noqa: E402

RUNTIME_ID = "rt1_12345678-1234-4123-8123-123456789abc"
FIRST = "ex1_11111111-1111-4111-8111-111111111111"
SECOND = "ex1_22222222-2222-4222-8222-222222222222"


class SilentJournal:
    def write(self, _kind: str, _text: str, _execution_id: str | None) -> None:
        return


class CellAsyncioTest(unittest.TestCase):
    def setUp(self):
        self.cell = runtime_cell.Cell(RUNTIME_ID, SilentJournal())

    def texts(self, result: dict) -> list[str]:
        return [item["text"] for item in result["outputs"]]

    def test_top_level_await_and_task_output_land_in_the_cell(self):
        result = self.cell.run(
            "import asyncio\n"
            "async def work(i):\n"
            "    await asyncio.sleep(0.01)\n"
            "    show_to_llm(f'task {i}', size=20)\n"
            "    return i\n"
            "values = await asyncio.gather(*(work(i) for i in range(3)))",
            FIRST,
            2048,
        )
        self.assertEqual(result["outcome"], {"kind": "ok"})
        self.assertEqual(
            self.texts(result),
            ["🔵 [INFO] task 0", "🔵 [INFO] task 1", "🔵 [INFO] task 2"],
        )
        later = self.cell.run("show_to_llm(values, size=20)", SECOND, 2048)
        self.assertEqual(self.texts(later), ["🔵 [INFO] [0, 1, 2]"])

    def test_a_pending_task_is_cancelled_and_never_reaches_a_later_cell(self):
        self.cell.run(
            "import asyncio\n"
            "async def late():\n"
            "    await asyncio.sleep(0.2)\n"
            "    show_to_llm('late', size=20)\n"
            "task = asyncio.create_task(late())\n"
            "await asyncio.sleep(0)",
            FIRST,
            2048,
        )
        later = self.cell.run(
            "import time\ntime.sleep(0.3)\nshow_to_llm(task.cancelled(), size=20)",
            SECOND,
            2048,
        )
        self.assertEqual(self.texts(later), ["🔵 [INFO] True"])

    def test_an_error_after_await_is_the_model_error(self):
        result = self.cell.run(
            "import asyncio\nawait asyncio.sleep(0)\nraise ValueError('boom')",
            FIRST,
            2048,
        )
        self.assertEqual(result["outcome"]["kind"], "model_error")
        self.assertIn('File "<cell>", line 3', result["outcome"]["traceback"])
        self.assertIn("ValueError: boom", result["outcome"]["traceback"])

    def test_sync_code_may_still_call_asyncio_run(self):
        result = self.cell.run(
            "import asyncio\nasync def one():\n    return 1\nshow_to_llm(asyncio.run(one()), size=8)",
            FIRST,
            2048,
        )
        self.assertEqual(self.texts(result), ["🔵 [INFO] 1"])


class AsyncioInterruptTest(protocol.RuntimeCase):
    def test_interrupting_an_await_keeps_the_runtime_and_its_variables(self):
        client = self.handshaken()
        first = protocol.execution_id()
        self.assertEqual(
            client.request("execute", executionId=first, code="kept = 7")["type"],
            "result",
        )
        running = protocol.execution_id()
        client.frame(
            "execute",
            executionId=running,
            code="import asyncio\nawait asyncio.sleep(30)",
        )
        time.sleep(0.3)  # let the cell reach its await
        self.assertEqual(client.request("interrupt", executionId=running)["type"], "ok")
        result = client.wait_for(
            lambda reply: reply["type"] == "result" and reply["executionId"] == running,
            "the interrupted result",
        )
        self.assertEqual(result["result"]["outcome"], {"kind": "interrupted"})
        reply = client.request(
            "execute",
            executionId=protocol.execution_id(),
            code="show_to_llm(kept, size=8)",
        )
        self.assertEqual(reply["result"]["outputs"], [{"text": "🔵 [INFO] 7"}])


if __name__ == "__main__":
    unittest.main()
