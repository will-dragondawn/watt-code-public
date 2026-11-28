"""F3 AC-4 unit: every execute frame carries one of the offered per-message limits.

A real runtime process refuses an execute without showMaxBytes or with a value
outside the choices, and applies the value it is given to show_to_llm.
"""

import sys
import unittest
import uuid
from pathlib import Path

PARALLEL = True

PROTOCOL_TESTS = (
    Path(__file__).resolve().parents[3]
    / "packages"
    / "runtime"
    / "tests"
    / "development"
    / "unit"
)
sys.path.insert(0, str(PROTOCOL_TESTS))
import test_server_protocol as protocol  # noqa: E402


class F3Ac4LimitsUnit(protocol.RuntimeCase):
    def raw_execute(self, client, **fields) -> str:
        request_id = str(uuid.uuid4())
        frame = {
            "v": 7,
            "requestId": request_id,
            "runtimeId": self.runtime.id,
            "type": "execute",
            "sessionId": protocol.SESSION_ID,
            "services": [],
            "executionId": protocol.execution_id(),
            "code": "show_to_llm('x' * 50000, size=100000)",
        }
        frame.update(fields)
        client.send_frame(frame)
        return request_id

    def test_a_missing_or_unoffered_limit_is_a_bad_frame(self):
        client = self.handshaken()
        for fields in (
            {},
            {"showMaxBytes": 1000},
            {"showMaxBytes": True},
            {"showMaxBytes": 2048.0},
            {"showMaxBytes": "2048"},
        ):
            request_id = self.raw_execute(client, **fields)
            reply = client.expect(
                lambda frame, rid=request_id: (
                    frame.get("requestId") in (rid, None)
                    and frame.get("type") == "error"
                ),
                f"the refusal of {fields}",
            )
            self.assertEqual(reply["code"], "BAD_FRAME", fields)
            client.close()
            client = self.handshaken()

    def test_the_given_limit_applies(self):
        client = self.handshaken()
        for limit in (2048, 32768):
            request_id = self.raw_execute(client, showMaxBytes=limit)
            reply = client.expect(
                lambda frame, rid=request_id: frame.get("requestId") == rid,
                "the result",
            )
            (item,) = reply["result"]["outputs"]
            self.assertLessEqual(len(item["text"].encode("utf-8")), limit)
            self.assertGreater(len(item["text"].encode("utf-8")), limit - 100)
            self.assertRegex(
                item["text"], r"\n\[truncated by show_to_llm: \d+ of 50000 bytes\]$"
            )


if __name__ == "__main__":
    unittest.main()
