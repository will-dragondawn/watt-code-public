"""The fixed texts of the service-background-calls sketch, and how they change older ones.

That sketch rewrites five places of the system prompt and the `wait`
description. The older text tests read their expected text from their own
feature's sketch; `apply` brings such a text up to date, so every test still
compares against owner-approved sketch text.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SKETCH = (
    ROOT / "tests" / "acceptance" / "sketches" / "service-background-calls.md"
).read_text(encoding="utf-8")
_FIXED = SKETCH[SKETCH.index("## 固定文字") : SKETCH.index("## 明确不做")]
(
    WAIT_DESCRIPTION,
    TOP_LEVEL_AWAIT,
    SVC_BG,
    RULES,
    SH_BG_HEAD,
    JOBS_LINE,
) = re.findall(r"```\n(.*?)\n```", _FIXED, re.S)
RULE_2, RULE_3 = RULES.splitlines()
SH_BG_SIGNATURE, SH_BG_FIRST_SENTENCE = SH_BG_HEAD.splitlines()

# Each new line replaces the one line of the older prompt that starts like this.
_REPLACED = {
    "Top-level `await` works.": TOP_LEVEL_AWAIT,
    "sh_bg(command: str,": SH_BG_SIGNATURE,
    "Start a command in the background": SH_BG_FIRST_SENTENCE,
    "    jobs() -> list": JOBS_LINE,
    "2. A command that may run longer": RULE_2,
    "3. Before `complete` or `give_up`": RULE_3,
}


def apply(prompt: str) -> str:
    """An older sketch's prompt text with this sketch's six lines in place."""
    lines = prompt.split("\n")
    for prefix, new in _REPLACED.items():
        (index,) = [i for i, line in enumerate(lines) if line.startswith(prefix)]
        lines[index] = new
    return "\n".join(lines)
