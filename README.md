# ple-harness

Our harness for **Physical Engineering's Last Exam (PLE)** on Kaggle — a
failure-covering system built around a single declared model.

**Declared model:** `google-cloud/claude-opus-5-5` (see
`nexus-harness/submission.yaml`). One model, declared once; the harness is
everything around it.

## Design principle

Engineering agents rarely fail because they cannot reason. They fail
because nothing checks their work before filing. In the benchmark's own
study, 23.2% of runs scored zero — 70.4% of those filed a deliverable that
a violated constraint voided, and 25.3% produced no deliverable at all.

This harness is designed so that its structure covers the solver's
characteristic failure modes:

- **Deterministic gates** (dimensions, units, ranges, deliverable schema)
  run after computation and again, on the actual bytes, immediately before
  filing.
- **An exit gate with a partial-answer fallback** — a run may end with a
  stated-assumption partial deliverable, never with silence.
- **A bounded repair loop** (≤3 cycles) that converts a caught failure
  into a re-derivation instead of a zero.
- **A cost governor** with a hard turn ceiling, a session-deadline link,
  and a filing reserve, so a run cannot reason past its own deadline.
- **A boot self-diagnosis** — every device (governor, ledger, gates,
  endpoints) proves it is alive before the first turn; a dead device is a
  recorded event, never a silent passenger.
- **An execution layer** that separates preparation from measurement:
  all 29 dev-task images are pre-built once, snapshotted into a
  layer-shared registry, and a readiness token gates every measured run.

The boundary of the claim is part of the design: the structure raises the
floor and narrows variance. It does not manufacture reasoning the model
cannot produce; such failures are classified separately (F-MODEL) and
reported, not hidden.

## Layout

| Path | What it is |
|---|---|
| `nexus-harness/` | The submitted harness: agent loop (`serve.py`), spec extraction, gates A–D, governor, ledger, tests. Built on the structure of the official `custom-openai` sample; the serve protocol in `taskbridge.py` is the sample's, the rest is ours. |
| `cost_governor.py` | The standalone cost governor the harness governor was transplanted from. |
| `execution/` | Preparation-line scripts: per-task image builds, snapshot registry, image verification. |

## Development disclosure

Development and measurement on the 29 public dev tasks use a self-hosted
open-weight model (**Qwen3-14B**) with a local judge, as the competition
explicitly permits when documented in the Writeup; rubric-style scores on
the dev path are therefore approximations. The declared model runs only
inside the official Stage 2 environment. All figures in the Writeup are
labelled *measured*, *cited*, or *modelled* accordingly.

## Status

Development snapshot (2026-12-13). The design is being revised through
measured inspection rounds — run first, receive the graders' defect list,
fix only what is flagged, re-inspect — and this repository is updated as
rounds complete. The commit SHA quoted at the top of the Writeup is the
state the Writeup describes.
