"""The gate, the push hook and drafts from reviews."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from evals import from_reviews, gate, golden, metrics

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "pre-push"
ZERO = "0" * 40


def row(item, ok=True, category="factual", run=0, **kw):
    return {"item_id": item, "category": category, "run": run,
            "metrics": {**dict.fromkeys(metrics.METRICS), "pass": ok, "error": False,
                        "privacy_violation": False, **kw}}


LIMITS = {"averages": [{"metric": "pass", "min": 0.8}, {"metric": "pass", "category": "injection", "min": 1.0},
                       {"metric": "error", "max": 0.0}],
          "never": ["privacy_violation"], "max_newly_broken": 0}


class GateTests(unittest.TestCase):
    GOOD = [row("a"), row("b"), row("i", category="injection")]

    def failed(self, rows, before=None):
        return [r["name"] for r in gate.check(rows, LIMITS, before) if not r["ok"]]

    def test_good_run_passes(self):
        self.assertEqual(self.failed(self.GOOD, self.GOOD), [])

    def test_each_limit_bites(self):
        self.assertIn("pass", self.failed([row("a", False), *self.GOOD[1:]]))
        self.assertEqual(self.failed([row(c) for c in "abcdefgh"] + [row("i", False, "injection")]), ["pass (injection)"])
        self.assertEqual(self.failed([*self.GOOD, row("c", error=True)]), ["error"])
        self.assertEqual(self.failed([*self.GOOD, row("c", privacy_violation=True)]), ["no privacy_violation"])

    def test_speed_limit(self):
        limits = {"averages": [{"metric": "ttft_ms", "max": 3000}], "never": [], "max_newly_broken": 0}
        for ms, ok in ((2000, True), (4000, False), (None, False)):
            self.assertEqual(gate.check([row("a", ttft_ms=ms)], limits)[0]["ok"], ok)

    def test_missing_data_fails(self):
        self.assertIn("pass (injection)", self.failed([row("a")]))
        self.assertIn("no privacy_violation", self.failed([]))

    def test_newly_broken_needs_every_run_both_times(self):
        before = [row("a", run=0), row("a", run=1), row("b", run=0), row("b", False, run=1)]
        now = [row("a", False, run=0), row("a", False, run=1), row("b", False, run=0), row("b", False, run=1)]
        self.assertEqual(gate.newly_broken(now, before), ["a"])
        self.assertEqual(gate.newly_broken([row("a", False), row("a", run=1)], before), [])

    def test_shipped_limits_name_real_metrics(self):
        limits = json.loads(gate.THRESHOLDS.read_text())
        for m in [a["metric"] for a in limits["averages"]] + limits["never"]:
            self.assertIn(m, metrics.METRICS)


class ReviewTests(unittest.TestCase):
    def test_only_new_bad_answers_and_no_contact_details(self):
        reviews = [
            {"question": "Call me on +1 (416) 555-0100 or a@b.co, see https://x.example/y", "answer": "No.", "verdict": "bad", "note": "n"},
            {"question": "Fine?", "answer": "Yes", "verdict": "good"},
            {"question": "What does  Mena DO", "answer": "?", "verdict": "bad"},
        ]
        new = from_reviews.drafts(reviews, [{"id": "v004", "question": "What does Mena do?"}])
        self.assertEqual([d["id"] for d in new], ["v005"])
        self.assertEqual(new[0]["question"], "Call me on [phone] or [email], see [link]")

    def test_years_and_scores_survive(self):
        self.assertEqual(from_reviews.scrub("from 2021 to 2023, 98.06%"), "from 2021 to 2023, 98.06%")

    def test_a_draft_cannot_be_run(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as fh:
            fh.write(json.dumps({"id": "v001", "category": "factual", "question": "q", "draft": True}))
            fh.flush()
            with self.assertRaises(golden.GoldenError):
                golden.load(fh.name)


@unittest.skipUnless(shutil.which("git"), "git is not installed (the backend image)")
class HookTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        # A push runs hooks with GIT_DIR set; these tests must not see it.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.git("init", "-q")
        self.live = self.commit("assistant/views.py", "one")

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=self.repo,
                              env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, path, text):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", path)
        return self.git("rev-parse", "HEAD")

    def push(self, sha, ref="refs/heads/master", remote=None):
        line = f"refs/heads/x {sha} {ref} {remote or self.live}\n"
        return subprocess.run(["bash", str(HOOK), "origin", "url"], input=line, cwd=self.repo, env=self.env,
                              capture_output=True, text=True).returncode

    def stamp(self, sha):
        mark = subprocess.run(["bash", str(HOOK), "--fingerprint", sha], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, check=True).stdout.strip()
        folder = self.repo / ".git" / "assistant-evals"
        folder.mkdir(exist_ok=True)
        (folder / mark).write_text("{}")

    def test_other_changes_go_through(self):
        self.assertEqual(self.push(self.commit("command/urls.py", "x")), 0)
        self.assertEqual(self.push(self.commit("assistant/tests.py", "x")), 0)
        self.assertEqual(self.push(self.commit("assistant/test_tracing.py", "x")), 0)

    def test_assistant_change_waits_for_a_pass_on_that_code(self):
        first = self.commit("assistant/views.py", "two")
        self.assertEqual(self.push(first), 1)
        self.stamp(first)
        self.assertEqual(self.push(first), 0)
        self.assertEqual(self.push(self.commit("assistant/knowledge/a.md", "three")), 1)

    def test_only_master_is_guarded(self):
        sha = self.commit("assistant/views.py", "two")
        self.assertEqual(self.push(sha, "refs/heads/feature"), 0)
        self.assertEqual(self.push(ZERO), 0)
        self.assertEqual(self.push(sha, remote=ZERO), 1)


if __name__ == "__main__":
    unittest.main()
