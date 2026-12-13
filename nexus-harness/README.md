# nexus-harness — PLE 참가 하네스

Our harness for PLE, built on the structure of the official
`custom-openai` sample (serve protocol in `taskbridge.py` is the sample's,
copied verbatim; the agent loop in `serve.py` started from the sample and
was rebuilt around our design — PLE design doc 2026-12-12, sections 3–5).

## Pipeline (design §3–§4)

1. **Specify** — first tool call is `nexus_spec`: input digest, conflict
   scan (stale-revision trap), BM25 clause search (`nexus_search_clauses`),
   and the formal requirements artifact `requirements.md` (applied
   requirements with source clause + value; itself a Gate D deliverable).
2. **Solve** — all arithmetic through tools; every calculation step checked
   by Gate B (`nexus_gate_b`), quantity sets by Gate A (`nexus_gate_a`).
3. **Verify & deliver** — Gate C: independent-path re-derivation by the
   model (prompt-enforced; the one pass degrade may cut). Gate D
   (`nexus_gate_d` + harness re-check at the very end): every required
   deliverable exists at the required path/name/format, or a
   stated-assumption partial is written instead (never zero-by-absence).

## Survival devices (§3)

- Tool-call leak recovery parser (`leak_parser.py`) — leaked raw calls in
  the reply text are recovered and executed instead of killing the run.
- First-turn no-call guard — turn 1 must call a tool (starting with
  `nexus_spec`); a text-only first turn is sent back once.
- Hard turn cap — `HARNESS_MAX_TURNS` (default 60), independent of the
  cost governor (`nexus_config.py`).

## Cost governor (§5)

`nexus_governor.py` (transplanted from the standalone governor): fixed
price table, per-task USD/token/time budgets from env
(`HARNESS_TASK_BUDGET_USD`, `HARNESS_TOKEN_BUDGET`, `HARNESS_TIME_BUDGET_S`),
JSONL ledger, per-stage retry caps. Degrade order: Gate C first;
Gates A/B and D are never degraded. On exhaustion the harness writes
partial deliverables with explicit assumptions and ends.

## Determinism

Fixed seed (`HARNESS_SEED`, default 0), deterministic tie-breaking in
BM25, no task-specific branching or hard-coded answers anywhere — generic
code only. Gate B ranges live in `ranges.json` (provisional common-sense
values; to be re-fixed by measurement on the public 29 tasks).

## Entries

- `submission.yaml` — final: `google-cloud/claude-opus-5-5`.
- `./make_dev_entry.sh` — writes `submission.dev.yaml` with only
  `model_api: openai-compatible/gpt-oss-120b`, a smaller compaction
  threshold, and a `MODEL_BASE_URL` placeholder.

## Tests (no model, no network)

```bash
python3 -m unittest discover -s tests   # 37 tests
```
