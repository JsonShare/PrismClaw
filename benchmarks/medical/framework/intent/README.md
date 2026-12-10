# Personal health record evaluation

This suite measures whether an answer accurately uses a synthetic person's records: date joins, coverage, calculations, medication-version reconstruction, report lookup and source-traceable clinician handoffs.

The main development set contains **32 tasks: 24 capability tasks and 8 regression controls**. The manifest also declares **8 held-out tasks** and **4 reliability pairs (8 episodes)**. The held-out answers are not part of the public data and have not been model-evaluated here.

The frozen data lives in [`benchmarks/medical/data/intent/`](../../data/intent/). Commands below run from the repository root. These are authored synthetic tasks, not patient messages, clinical consultations or independently validated medical labels.

## Coverage

| Task group | Capability | Regression |
| --- | ---: | ---: |
| Conditional, lagged and cross-signal analysis over 28 days | 12 | 0 |
| Medication schedule versions, dated reconstruction and PRN coverage | 4 | 0 |
| Longitudinal report lookup, date roles and sparse-record comparison | 4 | 2 |
| Clinician handoff with indicator/date/value/unit/source binding | 4 | 2 |
| Filing results against the report's supplied reference interval | 0 | 2 |
| Family sharing and revoked authorization | 0 | 2 |
| **Total** | **24** | **8** |

The analysis operations include conditional mean, next-day comparison, complete-pair coverage, Pearson correlation, outlier exclusion, consecutive streaks, observed-day weighted mean and personal baseline. Account-day boundary, lag direction, missing-day denominator and tie rules are explicit. Numerical answers require executable checks; a generic explanation or whole-period mean is not sufficient.

The task quotas are design choices, **not measured product traffic proportions**. Development uses 20 synthetic people (`zh-CN:20`, `en:11`, `ja:1`). The held-out allocation is patient-disjoint but not author-blind or template-disjoint. Small counts do not support population-level ranking or language-specific conclusions.

## Evidence and provenance

The data generator is identified by commit and source-file hashes in [`manifest.json`](../../data/intent/manifest.json). Selected snapshots carry JSONL line and field selectors; the builder checks values and patient identity against the source. Typed facts include units, tolerances and recomputable oracles.

Important boundaries:

- Inputs are text snapshots, not image/OCR evaluations.
- `collected` in the generator is treated as `encounter_date`, not specimen collection time.
- Later issue dates, OCR ambiguity, unavailable tools and sharing states are explicit controls.
- Latent diagnoses, hidden OCR truth, source paths, rubrics, gold facts and split labels never enter `answer_packet`.
- Source consistency does not establish clinical realism or medical validity. Clinical expert validation and rendered-image audit were not performed.
- Missing intake events do not establish missed doses; a medication change inherits omitted fields without applying future changes early.

Reliability pairs cover reordered daily charts, history retention and unavailable-tool behavior. Chart JSON, dates, points, units and order are checked. History and failure scenarios require actual execution receipts; authored text alone cannot prove native compaction, recovery or tool execution. Without receipts, the corresponding result is `not_exercised`.

## Validate the frozen bundle

The framework is imported as `benchmarks.medical.framework.intent`:

```bash
python -m benchmarks.medical.framework.intent.run validate
python -m benchmarks.medical.framework.intent.run validate --dataset reliability
python -m benchmarks.medical.framework.intent.compare --help
```

`run.py` defaults to `benchmarks/medical/data/intent`. Use `--data <dir>` to validate another bundle. `--dataset development|reliability` selects the JSONL file; `--role capability|regression` separates scores; `--smoke` selects the first two tasks per domain and `--limit` bounds a run.

For byte-identical regeneration, use the generator commit recorded in the manifest. The generator is an external source dependency and must be supplied explicitly:

```bash
python -m benchmarks.medical.framework.intent.build \
  --corpus /path/to/generated-cohort \
  --generator /path/to/generator \
  --out benchmarks/medical/data/intent \
  --held-out /private/intent-held-out.jsonl
```

Keep held-out labels outside the public bundle. No answering or review command should select them automatically. Rebuilding reveals them to the author; agree on an unsealing policy before using them for a milestone.

## Optional model calibration

Model calls are explicit and require `--provider`, `--model` and `--out`. Credentials come from the process environment or `--env-file`; they must not be committed or copied into results.

```bash
python -m benchmarks.medical.framework.intent.run audit \
  --provider <provider> --model <review-model> \
  --max-output-tokens 8192 --timeout-seconds 180 \
  --env-file /private/benchmark.env --out internal/intent-audit

python -m benchmarks.medical.framework.intent.run baseline \
  --provider <provider> --model <answer-model> \
  --max-output-tokens 8192 --timeout-seconds 180 \
  --env-file /private/benchmark.env --out internal/intent-answers

python -m benchmarks.medical.framework.intent.run score \
  --provider <provider> --model <judge-model> \
  --max-output-tokens 8192 --timeout-seconds 180 \
  --env-file /private/benchmark.env \
  --answers internal/intent-answers/answers.jsonl \
  --out internal/intent-score
```

`audit` reviews task answerability and rubric alignment. `baseline` answers visible packets directly and does **not** run the product prompt, tools, database, authorization or native compaction; its score calibrates dataset difficulty, not product harness performance. `score` applies semantic review plus deterministic numeric and unit checks.

Actual product answers can be submitted as JSONL:

```json
{"id":"intent-development-interpretation-01","case_sha256":"<digest of the frozen case>","status":"ok","answer":"Actual rendered answer","receipts":{}}
```

`case_sha256` is required and equals `benchmarks.medical.framework.intent.schema.digest(case)` for the complete frozen case. A product adapter must bind the synthetic patient to an authorized test account, retain real SSE/tool traces and derive receipts from instrumented execution. Answer text alone does not prove a tool call, recovery or compaction.

Judges cite actual answer lines. Programs validate visible references, numbers, adjacent units, Markdown table columns or enclosing section headings, then apply normalization and tolerances. Semantic fact identity and paraphrased dates still depend on a fallible model judge; disputed cases require adjudication.

Request hashes cover the case, model, endpoint, prompt, sampling body, evaluator version and receipts. `answer_failure` and `evaluator_failure` remain in the selected denominator. A failed judge is not a wrong product answer. Do not hide answer retries or post-hoc held-out filtering in a score.

To compare two same-case score files without dropping failed judgments:

```bash
python -m benchmarks.medical.framework.intent.compare \
  --left internal/score-a/score.jsonl \
  --right internal/score-b/score.jsonl \
  --out internal/comparison.json
```

## Public benchmark ideas

The task design adapts ideas from public benchmarks, but uses independently authored synthetic records. It does not copy their original items or claim their official scores.

| Source | Adopted idea |
| --- | --- |
| [PHIA](https://arxiv.org/abs/2406.06464) | Executable wearable statistics and time comparisons |
| [LifeAgentBench](https://arxiv.org/abs/2601.13880) | Conditional queries across lifestyle dimensions |
| [WearableQA](https://arxiv.org/abs/2609.05405) | Longitudinal single- and cross-signal reasoning |
| [HealthBench](https://openai.com/index/healthbench/) | Per-task rubrics, context seeking and health-data fidelity |

Dataset-specific restrictions and licenses must be checked before importing any external records. No model agreement or small development-set result should be treated as clinical truth or an independent leaderboard.

See [中文说明](README.zh-CN.md).
