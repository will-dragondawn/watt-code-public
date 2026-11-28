"""F6.5 AC-3 (the part without F6.3): a dropped connection stops the spending.

A caller that gives up (``asyncio.wait_for`` around the call, as a cell does it)
is a closed connection to the service. Within three seconds no new model
request goes out, the ones in flight are closed, the usage line says
``disconnected`` with what really happened, and the next ``ask`` is unaffected.
The 60-second limit and ``svc_bg(timeout=)`` reach the service as the same
closed connection; their cases wait for F6.3.
"""

import ast
import asyncio
import sys
import time
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "packages" / "semantic-service"
sys.path.insert(0, str(PACKAGE / "tests"))
import environment  # noqa: E402

environment.enter()

import stack  # noqa: E402
from semantic_service.reading.chunking import (  # noqa: E402
    effective_chunk_bytes,
    split_document,
)
from semantic_service.reading.concurrency import (  # noqa: E402
    AdaptiveConcurrency,
    call_with_retry,
)
from semantic_service.reading.config import Settings  # noqa: E402
from semantic_service.reading.documents import Document  # noqa: E402

QUESTION = "What is the needle value?"
SCRIPT = {
    "answers": {QUESTION: "the value is needle-42"},
    "needles": {QUESTION: "needle-42"},
    "delay": 1.0,
}


class Disconnect(unittest.TestCase):
    def test_a_cancelled_ask_stops_within_three_seconds_and_the_next_one_works(self) -> None:  # fmt: skip
        running = stack.Stack(SCRIPT, context_window=32_000)
        self.addCleanup(running.stop)
        large = running.write("large.txt", stack.numbered(70_000, {69_000: "needle-42"}))  # fmt: skip
        small = running.write("small.txt", stack.numbered(40, {7: "the needle-42 line"}))  # fmt: skip
        document = Document.from_bytes(large, Path(large).read_bytes())
        window = Settings(base_url="-", model="-", api_key="-", context_window=32_000)
        parts = split_document(document, chunk_bytes=effective_chunk_bytes(document, window))  # fmt: skip
        self.assertGreater(len(parts), 20)

        with self.assertRaises(TimeoutError):
            running.ask(QUESTION, [large], timeout=2)
        cancelled = time.time()
        time.sleep(10)

        first = running.provider_log()
        self.assertEqual([e for e in first if e["arrived"] > cancelled + 3], [])
        in_flight = [e for e in first if e["answered"] is None]
        self.assertGreater(len(in_flight), 0)
        for entry in in_flight:
            self.assertIsNotNone(entry["disconnected"])
            self.assertLess(entry["disconnected"], cancelled + 3)
        answered = [e for e in first if e["answered"] is not None]
        self.assertGreater(len(answered), 0)

        (line,) = running.usage()
        self.assertEqual((line["ending"], line["status"]), ("disconnected", None))
        self.assertEqual(
            [line[key] for key in ("chunks", "skim_calls", "close_read_calls", "merge_calls")],
            [None] * 4,
        )  # fmt: skip
        # Only the requests really sent are counted.
        self.assertEqual(line["attempts"], len(first))
        self.assertEqual(line["input_tokens"], sum(e["prompt_tokens"] for e in answered))  # fmt: skip
        self.assertEqual(line["output_tokens"], 20 * len(answered))

        answer = running.ask(QUESTION, [small])["structuredContent"]
        self.assertEqual(answer["status"], "answered")
        second = running.provider_log()[len(first) :]
        _, line = running.usage()
        self.assertEqual((line["ending"], line["attempts"]), ("returned", len(second)))
        self.assertEqual(line["input_tokens"], sum(e["prompt_tokens"] for e in second))  # fmt: skip


class Permits(unittest.TestCase):
    def test_a_cancelled_call_returns_its_permit(self) -> None:
        async def scenario() -> tuple[int, int]:
            limiter = AdaptiveConcurrency(4, initial_concurrency=2)
            calls = [
                asyncio.create_task(
                    call_with_retry(lambda: asyncio.sleep(30), limiter=limiter)
                )
                for _ in range(5)
            ]
            await asyncio.sleep(0.05)
            held = limiter.active
            for call in calls:
                call.cancel()
            await asyncio.gather(*calls, return_exceptions=True)
            return held, limiter.active

        self.assertEqual(asyncio.run(scenario()), (2, 0))


class NoDeadline(unittest.TestCase):
    def test_the_service_has_no_time_limit_around_ask(self) -> None:
        source = (PACKAGE / "semantic_service" / "server.py").read_text()
        names = {
            node.attr if isinstance(node, ast.Attribute) else node.id
            for node in ast.walk(ast.parse(source))
            if isinstance(node, (ast.Attribute, ast.Name))
        }
        self.assertEqual(names & {"wait_for", "timeout", "timeout_at", "call_later"}, set())  # fmt: skip
        from semantic_service.server import AskRequest

        self.assertEqual(sorted(AskRequest.model_fields), ["files", "question"])


if __name__ == "__main__":
    unittest.main()
