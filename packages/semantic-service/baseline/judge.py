"""Whether an answer passes its sample question.

The three functions are Watt v2's ``benchmark.py`` as they
were written: a question passes when its status is ``answered``, every
``expected_all`` word is in the answer and every ``citation_contains`` fragment
lies in the cited bytes; an ``expect_unanswered`` question passes when the
status is ``unanswered`` and the answer is empty.
"""

from __future__ import annotations

from pathlib import Path

# fmt: off

def _new_cited_bytes(result: dict, paths: dict[str, Path]) -> dict[str, bytes]:
    by_name = {name: path.read_bytes() for name, path in paths.items()}
    cited: dict[str, bytes] = {}
    for question in result["questions"]:
        pieces = [
            by_name[citation["document"]][citation["start_byte"] : citation["end_byte"]]
            for citation in question["citations"]
            if citation["document"] in by_name
        ]
        cited[question["question_id"]] = b"\n".join(pieces)
    return cited


def _evaluate(
    result: dict, questions: list[dict], cited_bytes: dict[str, bytes]
) -> dict[str, dict]:
    answers = {item["question_id"]: item for item in result["questions"]}
    evaluation: dict[str, dict] = {}
    for question in questions:
        question_id = question["question_id"]
        answer = answers.get(question_id, {"status": "missing", "answer": "", "gaps": ""})
        text = answer.get("answer") or ""
        evidence = cited_bytes.get(question_id, b"").decode("utf-8", "replace")
        if question.get("expect_unanswered"):
            passed = answer.get("status") == "unanswered" and not text.strip()
            reasons = [] if passed else [f"expected unanswered, got {answer.get('status')}"]
        else:
            missing = [item for item in question["expected_all"] if item not in text]
            uncited = [item for item in question["citation_contains"] if item not in evidence]
            passed = (
                answer.get("status") == "answered" and not missing and not uncited
            )
            reasons = []
            if answer.get("status") != "answered":
                reasons.append(f"status={answer.get('status')}")
            reasons.extend(f"answer missing {item!r}" for item in missing)
            reasons.extend(f"citation missing {item!r}" for item in uncited)
        evaluation[question_id] = {
            "passed": passed,
            "status": answer.get("status"),
            "answer": text,
            "gaps": answer.get("gaps") or "",
            "citation_bytes": evidence[:2000],
            "reasons": reasons,
        }
    return evaluation


def _summary(evaluation: dict[str, dict]) -> dict:
    passed = sum(1 for item in evaluation.values() if item["passed"])
    return {"passed": passed, "total": len(evaluation), "all_passed": passed == len(evaluation)}
