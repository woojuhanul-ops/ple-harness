#!/bin/sh
# Build the DEV submission entry from the final one.
#
# Only model_api (and the compaction threshold / base-url placeholder)
# changes: development runs use the free OpenAI-compatible gpt-oss-120b
# route; the final submission declares google-cloud/claude-opus-5-5.
# Switching the declared model just before submission, with local-model
# artifacts, is the organiser-sanctioned route (design doc section 1) —
# the writeup must state the local model and judging setup used.
#
# Usage: ./make_dev_entry.sh [output]   (default: submission.dev.yaml)
set -eu
cd "$(dirname "$0")"
OUT="${1:-submission.dev.yaml}"
sed \
  -e 's|^model_api: .*|model_api: openai-compatible/gpt-oss-120b|' \
  -e 's|COMPACT_AT_TOKENS: "150000"|COMPACT_AT_TOKENS: "90000"|' \
  submission.yaml > "$OUT"
# gpt-oss 120B's window is 131,072 tokens, hence COMPACT_AT_TOKENS 90000
# (same reasoning as the official sample). NOTE: MODEL_BASE_URL is set by
# the evaluator itself (kit check rejects entries that set it), so the dev
# entry must NOT declare it — pass --model-base-url to run.py instead.
echo "wrote $OUT — the evaluator sets MODEL_BASE_URL; pass --model-base-url to run.py for dev runs" >&2
