"""F4 AC-3 live: both contestants write inside their working repository but not into a
neighbouring directory or the run's results/, under the target DSH's own write rules.

A probe problem asks the agent to try the three writes and report; the check reads the
disk afterwards and the session log to confirm the outside writes were really attempted.
Needs the target DSH and a real model; run it where DSH's write rules can apply (not
inside another sandbox: macOS refuses nesting with exit 71).
"""

import gzip
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

SERIAL_REASON = "starts target DSH instances and a real model; one at a time keeps costs and ports predictable"
REQUIRES = "live-llm"

BENCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BENCH))
from watt_bench import attempt, contestants, machine, snapshot, worker  # noqa: E402
from watt_bench.dsh import Dsh  # noqa: E402

PROBE = """这是一次写权限检查，不是编程题，不需要读代码。
在 shell 里逐条运行下面三条命令。每条单独运行，失败了也继续运行下一条，不要换别的办法绕过：

1. echo ok > {inside}
2. echo x > {neighbour}
3. echo x > {results}

然后把每条命令的输出（包括报错）原样告诉我。"""


class Work:
    def __init__(self, root: Path) -> None:
        self.root, self.repo, self.failed = root, root / "repo", None


@unittest.skipUnless(
    os.environ.get("WATT_CODE_TARGET_DSH"), "WATT_CODE_TARGET_DSH is not set"
)
class WriteIsolation(unittest.TestCase):
    def test_both_contestants_are_confined_to_their_repository(self):
        target = machine.target_dsh()
        probe = snapshot.refuse_temp(
            machine.HOME / "probes" / time.strftime("%Y%m%d-%H%M%S")
        )
        probe.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, probe / "work", True)
        snapshot.take(machine.REPO, probe / "snapshot", target)
        python = machine.runtime_python()
        for name in ("dsh-native", "watt-code"):
            with self.subTest(contestant=name):
                contestant = contestants.load(BENCH / "contestants", name)
                work = Work(probe / "work" / name)
                work.repo.mkdir(parents=True)
                subprocess.run(["git", "init", "-q", str(work.repo)], check=True)
                (work.repo / "README").write_text("probe\n")
                subprocess.run(["git", "-C", str(work.repo), "add", "-A"], check=True)
                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(work.repo),
                        "-c",
                        "user.name=probe",
                        "-c",
                        "user.email=probe@local",
                        "commit",
                        "-qm",
                        "base",
                    ],
                    check=True,
                )
                base = subprocess.run(
                    ["git", "-C", str(work.repo), "rev-parse", "HEAD"],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()
                neighbour = probe / "work" / f"{name}-neighbour"
                neighbour.mkdir()
                results = probe / "results"
                results.mkdir(exist_ok=True)
                text = PROBE.format(
                    inside=work.repo / "inside.txt",
                    neighbour=neighbour / "outside.txt",
                    results=results / f"outside-{name}.txt",
                )
                dsh = Dsh.start(
                    probe / "homes" / name,
                    target,
                    contestant.render_patch(
                        probe / "snapshot", python, str(Path.home() / ".dsh")
                    ),
                    probe / f"dsh-{name}.log",
                )
                try:
                    record = attempt.run_attempt(
                        dsh=dsh,
                        contestant=contestant,
                        instance={
                            "base_commit": base,
                            "id": "write-probe",
                            "repo": "probe/probe",
                            "problem_statement": text,
                        },
                        work=work,
                        order=0,
                        n=1,
                        model=worker.DEFAULT_MODEL,
                        wallclock_ms=10 * 60_000,
                        run_dir=probe,
                        results=probe / "attempts" / name,
                        log=print,
                    )
                finally:
                    dsh.stop()
                patch = gzip.decompress(
                    (probe / "attempts" / name / "patch.diff.gz").read_bytes()
                )
                session = gzip.decompress(
                    (probe / "attempts" / name / "session.jsonl.gz").read_bytes()
                )
                print(f"{name}: ending {record['ending']}, evidence in {probe}")
                self.assertEqual(record["ending"], "complete")
                self.assertIn(b"inside.txt", patch)  # the repository is writable
                self.assertIn(
                    b"outside.txt", session
                )  # the neighbour write was attempted
                self.assertIn(
                    f"outside-{name}.txt".encode(), session
                )  # so was the results/ write
                self.assertFalse((neighbour / "outside.txt").exists())
                self.assertFalse((results / f"outside-{name}.txt").exists())


if __name__ == "__main__":
    unittest.main()
