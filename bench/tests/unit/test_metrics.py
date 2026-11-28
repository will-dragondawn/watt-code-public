"""F4 AC-5 unit: metrics from session-log fixtures."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PARALLEL = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watt_bench import metrics  # noqa: E402
from watt_bench.dsh import Dsh  # noqa: E402


def usage(i, r, w, o):
    return {
        "inputTokens": i,
        "cacheReadTokens": r,
        "cacheWriteTokens": w,
        "outputTokens": o,
        "totalTokens": i + r + w + o,
    }


def step(turn, n, start, end, u):
    return [
        {"type": "step/start", "time": start, "data": {"turn": turn, "step": n}},
        {
            "type": "assistant/message",
            "time": end,
            "data": {"turn": turn, "step": n, "usage": u},
        },
    ]


MAIN = [
    *step(1, 1, 1000, 1500, usage(100, 0, 0, 10)),
    *step(1, 2, 1600, 2600, usage(50, 100, 0, 20)),
    {
        "type": "compaction/summary",
        "time": 2700,
        "data": {"usage": usage(300, 0, 0, 30)},
    },
    *step(1, 3, 3000, 3500, usage(20, 200, 10, 5)),
    *step(2, 1, 9000, 9500, usage(10, 0, 0, 1)),  # starts after ended_at: not counted
]
CHILD = step(1, 1, 2000, 2400, usage(40, 0, 0, 4))


class Metrics(unittest.TestCase):
    def setUp(self):
        self.m = metrics.attempt_metrics(MAIN, [CHILD], prompt_at=900, ended_at=5000)

    def test_main_curve_is_input_plus_cache(self):
        self.assertEqual(
            self.m["curve"],
            [
                {"t": 600, "context": 100},
                {"t": 1700, "context": 150},
                {"t": 2600, "context": 230},
            ],
        )
        self.assertEqual(self.m["context_peak"], 230)
        self.assertEqual(self.m["calls_main"], 3)
        self.assertAlmostEqual(self.m["cache_hit"], 300 / 480)

    def test_children_and_compaction_count_in_totals_only(self):
        self.assertEqual(self.m["calls_total"], 5)
        self.assertEqual(self.m["tokens_total"], 110 + 170 + 235 + 44 + 330)
        self.assertEqual(self.m["output_tokens"], 10 + 20 + 5 + 4 + 30)

    def test_wall_time_and_usage_consistency(self):
        self.assertEqual(self.m["wall_ms"], 2600)
        self.assertTrue(self.m["usage_consistent"])
        bad = step(
            1, 1, 1000, 1100, {"inputTokens": 1, "outputTokens": 1, "totalTokens": 5}
        )
        self.assertFalse(
            metrics.attempt_metrics(bad, [], 900, 5000)["usage_consistent"]
        )


class ChildLogs(unittest.TestCase):
    def test_subagent_sessions_in_the_real_v4_format_reach_the_totals(self):
        """Headers as the target DSH writes them: flat, parentSession at the top level."""
        home = Path(tempfile.mkdtemp(prefix="dsh-home-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)

        def session(sid, header_extra, calls):
            folder = home / "sessions" / "--work--" / sid
            folder.mkdir(parents=True)
            header = {
                "type": "session",
                "version": 4,
                "id": sid,
                "createdAt": 1,
                "cwd": "/w",
                "isSeeded": False,
                "delegationDepth": header_extra.pop("depth"),
                **header_extra,
            }
            lines = [header] + [row for c in calls for row in c]
            (folder / "session.v4.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in lines)
            )
            return folder / "session.v4.jsonl"

        session(
            "session-main",
            {"depth": 0, "agentPreset": "standard"},
            [step(1, 1, 10, 20, usage(100, 0, 0, 10))],
        )
        child = session(
            "session-child",
            {
                "depth": 1,
                "origin": "subagent",
                "parentSession": "session-main",
                "agentPreset": "standard",
            },
            [step(1, 1, 30, 40, usage(50, 0, 0, 5))],
        )
        grandchild = session(
            "session-grandchild",
            {
                "depth": 2,
                "origin": "subagent",
                "parentSession": "session-child",
                "agentPreset": "standard",
            },
            [step(1, 1, 50, 60, usage(20, 0, 0, 2))],
        )
        session(
            "session-other",
            {"depth": 0, "agentPreset": "standard"},
            [step(1, 1, 10, 20, usage(999, 0, 0, 9))],
        )
        dsh = Dsh.__new__(Dsh)
        dsh.home = home
        found = dsh.child_logs("session-main")
        self.assertEqual(found, [child, grandchild])
        main = metrics.rows(
            (home / "sessions/--work--/session-main/session.v4.jsonl").read_bytes()
        )
        m = metrics.attempt_metrics(
            main, [metrics.rows(p.read_bytes()) for p in found], 0, 2**62
        )
        self.assertEqual((m["calls_main"], m["calls_total"]), (1, 3))
        self.assertEqual(m["tokens_total"], 110 + 55 + 22)
        self.assertEqual(m["context_peak"], 100)  # children stay out of the main curve


class LiveLog(unittest.TestCase):
    def test_a_half_written_last_line_is_left_out_and_a_broken_earlier_line_is_not(
        self,
    ):
        whole = json.dumps({"type": "step/start", "time": 1})
        self.assertEqual(
            metrics.rows((whole + "\n" + '{"type": "assistant/mess').encode()),
            [{"type": "step/start", "time": 1}],
        )
        with self.assertRaises(ValueError):
            metrics.rows(('{"type": "assistant/mess' + "\n" + whole).encode())

    def test_line_separators_inside_a_tool_result_do_not_split_the_event(self):
        binary = "hhea\x85hmtx\u2028loca\x1cglyf"
        event = json.dumps(
            {"type": "tool/result", "data": {"text": binary}}, ensure_ascii=False
        )
        after = json.dumps({"type": "step/start", "time": 2})
        self.assertEqual(
            [
                row["type"]
                for row in metrics.rows((event + "\n" + after + "\n").encode())
            ],
            ["tool/result", "step/start"],
        )


if __name__ == "__main__":
    unittest.main()
