"""F4 export unit: coarse overview first, then one full file per model call with its increment."""

import json
import sys
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import export  # noqa: E402


def usage(i, r, o):
    return {
        "inputTokens": i,
        "cacheReadTokens": r,
        "cacheWriteTokens": 0,
        "outputTokens": o,
    }


ROWS = [
    {
        "type": "system/message",
        "time": 0,
        "data": {"message": {"content": [{"type": "text", "text": "# SYSTEM"}]}},
    },
    {
        "type": "user/message",
        "time": 1000,
        "data": {"content": [{"type": "text", "text": "Fix the bug."}]},
    },
    {
        "type": "assistant/message",
        "time": 3000,
        "data": {
            "usage": usage(100, 900, 40),
            "message": {
                "content": [
                    {"type": "reasoning", "text": "think " * 300},
                    {
                        "type": "tool-call",
                        "id": "c1",
                        "name": "execute_code",
                        "arguments": json.dumps(
                            {
                                "code": "\nx = read_file('a.py')\nshow_to_llm(x, size=900)"
                            }
                        ),
                    },
                ]
            },
        },
    },
    {
        "type": "tool/result",
        "time": 3500,
        "data": {
            "message": {
                "toolCallId": "c1",
                "content": [{"type": "text", "text": "y" * 5000}],
            }
        },
    },
    {
        "type": "assistant/message",
        "time": 6000,
        "data": {
            "usage": usage(50, 2000, 10),
            "message": {"content": [{"type": "text", "text": "Done."}]},
        },
    },
]
ATTEMPT = {
    "instance": "o__r-1",
    "contestant": "watt-code",
    "ending": "complete",
    "prompt_accepted_at": 1000,
    "metrics": {
        "calls_main": 2,
        "calls_total": 2,
        "tokens_total": 3100,
        "output_tokens": 50,
        "context_peak": 2050,
        "cache_hit": 0.9,
        "wall_ms": 5000,
    },
}


class Export(unittest.TestCase):
    def setUp(self):
        self.calls = export.steps(ROWS)

    def test_each_call_carries_only_what_was_added_since_the_last(self):
        self.assertEqual(
            [[label for label, _ in c["sent"]] for c in self.calls],
            [["用户侧消息"], ["工具结果"]],
        )
        self.assertEqual(len(self.calls[1]["sent"][0][1]), 5000)

    def test_overview_is_one_line_per_step(self):
        text = export.overview(ATTEMPT, self.calls, True, {"model": "m"})
        self.assertIn("结束方式 complete · 官方判分 做对", text)
        self.assertIn(
            "| [1](steps/001.md) | +2s | 1000 | 40 | +1000 | 12 字 | `execute_code` x = read_file('a.py') |",
            text,
        )
        self.assertIn(
            "| [2](steps/002.md) | +5s | 2050 | 10 | +1050 | 5000 字 | 回复：Done. |",
            text,
        )

    def test_a_multi_field_call_shows_its_command_not_a_brace(self):
        block = {
            "type": "tool-call",
            "name": "bash",
            "arguments": '{"command": "pytest -q tests/test_x.py", "description": "run tests"}',
        }
        self.assertEqual(export._what([block]), "`bash` pytest -q tests/test_x.py")

    def test_step_files_are_complete(self):
        text = export.step_file(1, self.calls[0], 1000)
        self.assertIn(
            "context 1000（input 100 / cache read 900 / cache write 0）· output 40",
            text,
        )
        self.assertIn("### 思考（1800 字）", text)
        self.assertIn("think " * 299, text)
        self.assertIn(
            "```python\n\nx = read_file('a.py')\nshow_to_llm(x, size=900)\n```", text
        )
        self.assertIn("y" * 5000, export.step_file(2, self.calls[1], 1000))


if __name__ == "__main__":
    unittest.main()
