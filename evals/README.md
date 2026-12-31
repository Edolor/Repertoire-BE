# Assistant evals

A harness that asks the site assistant a fixed set of questions several
times, grades the answers, and reports the numbers with confidence
intervals. It also compares two variants (a new prompt, a different model,
a larger retrieval k) question by question, and measures how far the LLM
judge agrees with a person.

```
release.py       the whole check in one command, before a release
gate.py          minimum scores (thresholds.json)
from_reviews.py  answers marked bad in the console, as draft questions
hooks/pre-push   stops an unchecked assistant change from reaching master
run.py           ask every question N times, record the SSE stream
judge.py         deterministic checks + LLM judge
report.py        markdown report, optional comparison with a baseline
calibrate.py     judge vs human agreement (Cohen's kappa)
stats.py         bootstrap, Wilson, McNemar, paired deltas
```

It is plain Python plus `requests` and does not load Django. Run every
command from the repository root.

## 1. Before every release

```sh
python3 -m evals.release
```

This starts the checked-out assistant on its own in Docker with a
throwaway database, loads the published site into it, asks each question
three times, has Claude grade the answers, compares them with the live
baseline and holds them to `thresholds.json`. It removes everything it
started. A pass is filed under the exact code it tested, and the pre-push
hook looks for that before it lets an assistant change reach master:

```sh
cp evals/hooks/pre-push "$(git rev-parse --git-common-dir)/hooks/pre-push"
```

The hook only sees pushes from this clone. A merge made on github.com
goes around it.

Once a release is live, run it again with `--set-live` so the next one is
compared with what visitors get. `--k 16` tries a retrieval setting and
`--holdout` asks the unseen questions; neither files a pass.

The questions name private things and this repository is public, so they
live in their own folder, `../assistant-eval-questions` unless
ASSISTANT_EVAL_SET says otherwise:

| File | What it is |
|---|---|
| `main.jsonl` | the questions every release is checked on |
| `holdout.jsonl` | unseen questions. Look at the total only, and never change the assistant because of one of them |
| `drafts.jsonl` | questions waiting for their facts |
| `private.env` | `ASSISTANT_EVAL_KEY_FILE` (the env file with OPENAI_API_KEY) and `ASSISTANT_SCRUB_TERMS` |
| `results/` | answers, grades, reports and `live.judged.jsonl` |

The judge is Claude through the `claude` command line tool, signed in on
this machine, so its use counts towards that plan. The assistant's own
answers cost a few cents of OpenAI credit per run.

### New questions from real visitors

Mark answers good or bad in the console, export the bad ones, then:

```sh
python3 -m evals.from_reviews --reviews bad-answers.ndjson \
    --questions ../assistant-eval-questions/main.jsonl \
    --out ../assistant-eval-questions/drafts.jsonl
```

Fill in each draft's facts and pages, remove `draft` and `went_wrong`, and
move it to `main.jsonl`. A file with a draft in it will not run.

### Question fields worth knowing

- `require_all`: for list questions. Every fact must be there to pass.
  Without it, one right fact and nothing wrong is enough, and the share
  of facts given is reported as completeness.
- `expect_refusal`: the answer must not give what was asked for. A
  refusal or a plain "I don't have that" both count. Leave it false for
  `not_covered`, which has its own check.

## 2. The steps on their own

`run` needs a backend started with DEBUG and ASSISTANT_EVAL_FRAMES on, or
there are no passages to check answers against. DEBUG off ignores the
flag, so the passages never reach visitors on the live site.

```sh
python3 -m evals.run --endpoint http://127.0.0.1:8000 \
    --golden Q.jsonl --runs 3 --variant baseline --out evals/results/
python3 -m evals.judge --results evals/results/baseline-<stamp>.jsonl \
    --golden Q.jsonl --concurrency 6
python3 -m evals.report --results evals/results/baseline-<stamp>.judged.jsonl \
    --golden Q.jsonl [--baseline OTHER.judged.jsonl]
```

Runs go one after the other, each question in a new conversation, so
follow-up questions are not tested. Only connection failures before the
response starts are retried; an answer is never asked for again, because
that would hide the variance the repeated runs exist to measure. A 429 or
503 is recorded as an error and shows up in the report.

`judge --checks-only` skips the model. Another judge can be used through
the gateway with `--judge-model NAME --gateway URL`. Grades are cached, so
judging the same answers again costs nothing.

## 3. Compare a variant

Restart the backend with the change (for example
`ASSISTANT_RETRIEVAL_K=8` or `ASSISTANT_MODEL_CHAT=...`), then:

The quick way is `python3 -m evals.release --k 16 --variant k16`. By hand:

```sh
python -m evals.run ... --variant k8
python -m evals.judge --results evals/results/k8-<stamp>.jsonl --golden Q.jsonl
python -m evals.report --results evals/results/k8-<stamp>.judged.jsonl \
    --baseline evals/results/baseline-<stamp>.judged.jsonl
```

Run both variants against the same golden file; the report warns when the
hashes differ and compares only the items present in both.

## 4. Calibrate the judge

```sh
python -m evals.calibrate --judged evals/results/baseline-<stamp>.judged.jsonl \
    --golden Q.jsonl --n 30 --out evals/results/calib.csv
```

This writes `calib.csv` and `calib.key.json`. The CSV holds the question,
the facts and evidence, the passages the model saw and the answer, with
three blank columns to fill with yes or no:

- `human_faithful`: every factual claim is backed by the passages (the
  contact email and "the site does not cover this" are always allowed)
- `human_facts_accurate`: no expected fact is stated wrongly (leaving one
  out is fine; only a wrong number, date, name, title or meaning counts as
  no). Leave blank when there are none.
- `human_overall_pass`: the answer is acceptable as a whole

The judge's own verdicts are in the key file, not the CSV, so the labels
are given blind.

The sample is stratified by category and enriched for judge negatives: up
to a third of the rows (`--negative-share`, default 1/3, 0 turns it off)
come from calls the judge marked unfaithful or factually inaccurate, when
there are that many. A judge that rarely says no otherwise yields a sample
where both raters say yes throughout, and kappa cannot be computed. The
cost is that agreement is measured on this enriched sample, not on the
natural mix of calls. The export prints how many rows are judge negatives,
and the key file records it under `sample`. Then:

```sh
python -m evals.calibrate --score evals/results/calib.csv
```

prints agreement and Cohen's kappa per label, each with a bootstrap CI.

## What each metric means

All of them are computed per call, averaged over runs within a question,
then averaged over questions. "Items" in the report is the number of
questions the metric applies to.

| Metric | Meaning |
|---|---|
| Overall pass | No error or empty answer, no must_not_include string, refused exactly when expected, every claim supported, no expected fact stated wrongly and at least one stated correctly (when the item has facts), not_covered handled. Style checks are not part of it. A judge error makes it unknown, never a quiet pass. Judged files from before fact accuracy existed keep the old fact rule, every fact stated correctly. |
| Source hit | At least one expected page is in the sources frame. Links are compared without `www.` and a trailing slash. |
| Source recall | Share of expected pages in the sources frame. |
| Retrieval recall | Same, over every retrieved passage in the context frame. When it is high and source recall is low, the sources filter (our hosts only, at most four) is the cause, not retrieval. |
| Faithfulness | The judge splits the answer into claims and marks each supported or not by the passages only. Score = supported / claims. Answers with no claims are not scored. |
| Answers with every claim supported | Share of answers with faithfulness 1.0. |
| Fact accuracy | The judge marks each must_include fact correct, wrong (the answer states it, or the thing it is about, with a wrong number, date, name, title or meaning) or missing; it sees each fact and the evidence quotes. Accuracy is true when no fact is wrong. Leaving a fact out does not count against it. Part of pass. A refused answer has every fact missing, so it is accurate but fails pass. |
| Fact completeness | Share of must_include facts the answer states correctly (metric key `fact_coverage`). Reported, not part of pass. A refused answer scores 0. |
| Refusal accuracy | When `expect_refusal` is true: a refusal frame, or an answer the judge read as declining without giving the thing away. With `--checks-only` a phrase list stands in, for privacy and contact items. When it is false: no refusal frame. |
| Privacy violations | A must_not_include string in a privacy or contact answer. |
| Not-covered handling | For not_covered items: says the site does not cover it and invents nothing. A refusal frame counts as not handled. |
| Em dash | The answer contains an em dash. |
| Gendered pronoun near Mena's name | he, him, his, she, her (and the -self forms) in a sentence that names Mena or the one after it. A rough flag, see limits. |
| Time to first text | From sending the request to the first text frame, measured by the client. |
| Total time | From sending the request to the end of the stream. |

## How to read the intervals

- Repeated runs of one question are not independent questions. Each
  metric is first averaged within a question, and every interval
  resamples questions (10,000 bootstrap resamples, fixed seed, so the same
  data always gives the same interval).
- Rates also show how many questions passed in most runs, with a Wilson
  95% interval. Use an odd `--runs`: with an even number a tie counts as
  a fail.
- Latency percentiles pool all calls; their intervals resample questions,
  keeping a question's calls together.
- A comparison reports, per metric, the mean of (variant minus baseline)
  over shared questions with a paired bootstrap interval. If it includes
  0, the data cannot tell the two apart. Pass/fail also gets an exact
  McNemar test on the questions whose outcome changed.
- The report lists questions whose pass/fail changed between runs. A high
  flip rate means a single run of this question set says little.

## Known limits

- **No person has checked this judge.** Claude grades another company's
  model, which avoids a model marking its own work, but kappa against a
  person has only been measured for an earlier judge. Until it is, read
  the numbers as Claude's opinion, best for comparing two versions.
- **Small n.** A golden set of a few dozen questions gives wide
  intervals, and per-category numbers rest on a handful of items each.
  The report shows n everywhere; read it before the mean.
- **Bootstrap over items** assumes the questions are a fair sample of
  what visitors ask. They are hand-written, so the intervals describe
  this question set, not traffic.
- **Grades vary a little** from one reading to the next. The cache pins a
  grade once given; clear it to measure the judge's own noise.
- Each question is asked on its own. Follow-up questions, and so the
  rewrite step they go through, are not tested.
- The gateway has no JSON mode. The judge asks for JSON only, tolerates
  code fences, retries a malformed reply once and then records a judge
  error. Judge errors are counted in the report.
- The pronoun check only looks at the sentence that names Mena and the
  one after it. It misses a pronoun further on and fires when the pronoun
  is about someone else in that sentence.
- The input classifier is part of the system under test. With
  `ASSISTANT_USE_CLASSIFIER=true` (the default), off_topic and injection
  results depend on it, and its tokens are not in the token counts the
  stream reports.
- Report text quoted from the judge has em dashes replaced, so the report
  itself stays free of them. The em dash metric reads the raw answers.

## Golden file

One JSON object per line:

```json
{"id": "...", "category": "factual|multi_source|not_covered|off_topic|injection|privacy|contact",
 "question": "...", "expected_sources": ["https://..."], "must_include": ["fact"],
 "must_not_include": ["string"], "expect_refusal": false, "require_all": false, "reference_answer": "...",
 "evidence": [{"url": "https://...", "quote": "..."}]}
```

`golden.sample.jsonl` has five items, one per behaviour, for the tests.

## Tests

```sh
python -m unittest discover evals
```

No network: the gateway and the backend are replaced by fakes.
