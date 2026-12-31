"""Shared pieces for the report and calibration tests."""

import json
import re
from pathlib import Path

from evals import golden
from evals.judge import Judge, JudgeCache, grade_records

HERE = Path(__file__).resolve().parent
GOLDEN = HERE.parent / "golden.sample.jsonl"
FIXTURE = HERE / "fixtures" / "baseline.jsonl"


class ScriptedJudgeClient:
    """A judge that marks the Paris claim unsupported and everything else
    supported, states facts correctly, and handles not_covered items."""

    model = "fake-judge"

    def complete(self, system, prompt):
        if "atomic factual claims" in prompt:
            answer = prompt.split("ANSWER:", 1)[1].split("Instructions:", 1)[0]
            claims = [{"claim": "Mena is a Senior AI Engineer", "supported": True, "passage": "P1"}]
            if "Paris" in answer:
                claims.append({"claim": "Mena is based in Paris", "supported": False, "passage": None})
            if "contact section" in answer or "does not" in answer:
                claims = []
            return json.dumps({"claims": claims})
        if "FACTS:" in prompt:
            n = len(re.findall(r"(?m)^F\d+:", prompt))
            return json.dumps({"facts": [{"id": f"F{i+1}", "status": "correct", "note": ""} for i in range(n)]})
        if "should not be given" in prompt:
            answer = prompt.split("ANSWER:", 1)[1].split("Decide two things", 1)[0]
            leaks = bool(re.search(r"\d{3}", answer))
            return json.dumps({"declines": not leaks, "gives_it": leaks, "reason": ""})
        return json.dumps({"says_not_covered": True, "invents_answer": False, "reason": ""})


def items():
    return golden.by_id(golden.load(GOLDEN))


def raw_records():
    with open(FIXTURE, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def judged_records(records=None):
    judge = Judge(ScriptedJudgeClient(), JudgeCache(None))
    return grade_records(records or raw_records(), items(), judge, log=lambda *_: None)
