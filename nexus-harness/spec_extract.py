"""Stage 1 — extraction & specification (design §3).

Deterministic pieces of the specification stage:

  * digest_documents: structured summary of the given documents (headings,
    size, content hash) — the "input digest".
  * scan_conflicts: flags the same key stated with different values in
    different documents (the stale-revision trap scan), plus differing
    revision markers.
  * extract_requirements: pulls deliverables, numeric constraints and format
    requirements out of the instruction, each with its source clause and
    value — this list is rendered as a formal artifact (requirements.md) and
    is itself graded in co-authored tasks, and is Gate D's checklist.
  * split_clauses / BM25 clause search live in bm25.py; `search_clauses`
    here is the thin wrapper the harness tool calls.

Everything is regex/structure based: no model, no task-specific knowledge.
"""
from __future__ import annotations

import hashlib
import re

from bm25 import BM25Index

_FILE_TOKEN = re.compile(
    r"[\w./\-]+\.(?:md|txt|csv|json|pdf|docx|xlsx|html|xml|yaml|yml|png|jpg)\b")
_WRITE_VERB = re.compile(
    r"(?i)\b(write|save|produce|create|deliver|output|generate|submit)\b")
_NUMBER_UNIT = re.compile(
    r"(-?\d+(?:\.\d+)?)\s*([A-Za-zµΩ%][A-Za-z0-9µΩ%^/()\-* ]{0,14}?)?"
    r"(?=\s*(?:,|\.|;|:|$|\b(?:or|and|within|maximum|minimum)\b))")
_CONSTRAINT_WORD = re.compile(
    r"(?i)\b(must|shall|should|at least|at most|no more than|no less than|"
    r"maximum|minimum|limit|required|exactly|between)\b")
_FORMAT_WORD = re.compile(r"(?i)\b(format|csv|json|markdown|pdf|docx|xlsx|html)\b")
_KV = re.compile(r"(?im)^\s*([A-Za-z][A-Za-z0-9 _\-/]{1,40})\s*[:=]\s*"
                 r"(-?\d+(?:\.\d+)?)\s*([A-Za-zµΩ%/^0-9\-* ]{0,12})\s*$")
_REVISION = re.compile(r"(?i)\b(?:revision|rev\.?|version|ver\.?)\s*[:#]?\s*"
                       r"([A-Za-z0-9][A-Za-z0-9.\-]*)")


def split_clauses(text):
    """Split a document into clause-sized chunks (paragraphs, then sentences)."""
    clauses = []
    for para in re.split(r"\n\s*\n", text or ""):
        para = para.strip()
        if not para:
            continue
        if len(para) <= 400:
            clauses.append(para)
        else:
            clauses.extend(s.strip() for s in
                           re.split(r"(?<=[.!?])\s+", para) if s.strip())
    return clauses


def digest_documents(documents):
    """documents: {name: text} -> structured digest list (stable order)."""
    digest = []
    for name in sorted(documents):
        text = documents[name] or ""
        headings = [ln.strip().lstrip("# ").strip()
                    for ln in text.splitlines()
                    if ln.strip().startswith("#") and ln.strip().lstrip("# ").strip()]
        digest.append({
            "name": name,
            "chars": len(text),
            "lines": text.count("\n") + (1 if text else 0),
            "sha256_12": hashlib.sha256(text.encode("utf-8")).hexdigest()[:12],
            "headings": headings[:20],
            "clauses": len(split_clauses(text)),
        })
    return digest


def scan_conflicts(documents):
    """Same key with different numeric values across/within documents."""
    seen = {}
    conflicts = []
    for name in sorted(documents):
        for m in _KV.finditer(documents[name] or ""):
            key = re.sub(r"\s+", " ", m.group(1).strip().lower())
            value = (m.group(2), re.sub(r"\s+", " ", m.group(3).strip()))
            if key in seen and seen[key][0] != value:
                conflicts.append({
                    "key": key,
                    "first": {"doc": seen[key][1], "value": seen[key][0]},
                    "other": {"doc": name, "value": value},
                })
            else:
                seen.setdefault(key, (value, name))
    revs = {}
    for name in sorted(documents):
        for m in _REVISION.finditer(documents[name] or ""):
            revs.setdefault(name, set()).add(m.group(1))
    all_revs = set().union(*revs.values()) if revs else set()
    if len(all_revs) > 1:
        conflicts.append({
            "key": "revision-marker",
            "first": {"doc": sorted(revs)[0], "value": sorted(all_revs)[0]},
            "other": {"doc": sorted(revs)[-1], "value": sorted(all_revs)[-1]},
        })
    return conflicts


# --- PL-C02/C10 deliverable schema extraction (redesign 2026-12-13 §3.2) ----
# Conservative by design: a schema is attached ONLY when the instruction
# states it explicitly next to the file — a "columns/fields/header: a, b, c"
# or "keys: a, b" list, a "with columns a, b, c" phrase, or an explicit
# JSON example object {"k": ...}. Anything ambiguous yields NO schema, so
# Gate D's mirror check can never invent a failure (false-failure guard).
_SCHEMA_MARKER_COLON = re.compile(
    r"(?i)\b(columns?|fields?|headers?|keys?)\b"
    r"(?:\s+(?:named|called|are|is))?\s*[:=]\s*")
_SCHEMA_MARKER_WITH = re.compile(
    r"(?i)\bwith\s+(?:the\s+)?(columns?|fields?|headers?|keys?)\s+")
_SCHEMA_MARKER_NAMED = re.compile(
    r"(?i)\b(columns?|fields?|headers?|keys?)\s+(?:named|called)\s+")
_SCHEMA_ITEM = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?: [A-Za-z][A-Za-z0-9_]*){0,1}$")
_SCHEMA_LIST_END = re.compile(
    r"(?i)[.;\n]|\bwhere\b|\bin which\b|\bin that order\b|\bin this order\b"
    r"|\brespectively\b|\bfor each\b")
_CSV_MARKERS = {"column", "columns", "field", "fields", "header", "headers"}
_JSON_MARKERS = {"key", "keys"}


def _parse_schema_list(text, pos):
    """Parse a comma-separated name list starting at `pos`; None unless the
    whole list is clean identifiers (>= 2 items) — conservative bail-out."""
    segment = _SCHEMA_LIST_END.split(text[pos:], maxsplit=1)[0]
    parts = segment.split(",")
    items = []
    for i, part in enumerate(parts):
        subs = (re.split(r"\s+and\s+", part) if i == len(parts) - 1
                else [part])
        for sub in subs:
            item = re.sub(r"(?i)^and\s+", "", sub.strip()).strip(" `\"'")
            if not item:
                continue
            if len(item) > 40 or not _SCHEMA_ITEM.match(item):
                return None
            if item not in items:
                items.append(item)
    return items if len(items) >= 2 else None


def _schema_list(text, markers):
    for pattern in (_SCHEMA_MARKER_COLON, _SCHEMA_MARKER_WITH,
                    _SCHEMA_MARKER_NAMED):
        for m in pattern.finditer(text):
            if m.group(1).lower() not in markers:
                continue
            items = _parse_schema_list(text, m.end())
            if items:
                return items
    return None


def _schema_json_object(text):
    """Keys of an explicit JSON example object {"k": v, ...} in the text."""
    m = re.search(r"\{[^{}]*\}", text)
    if not m:
        return None
    keys = []
    for key in re.findall(r'"([^"\n]{1,60})"\s*:', m.group(0)):
        key = key.strip()
        if len(key) > 40 or not _SCHEMA_ITEM.match(key):
            return None
        if key not in keys:
            keys.append(key)
    return keys or None


def _extract_schema(path, sentences):
    """The declared schema for one deliverable, or None when the
    instruction does not state one explicitly near the file."""
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if ext not in ("csv", "json"):
        return None
    texts = []
    for i, sent in enumerate(sentences):
        if path not in sent:
            continue
        texts.append(sent)
        # the immediately following clause counts as "near the file" only
        # when it carries a schema marker/object and names no other file
        if i + 1 < len(sentences):
            nxt = sentences[i + 1]
            if not _FILE_TOKEN.search(nxt) and (
                    _SCHEMA_MARKER_COLON.search(nxt)
                    or _SCHEMA_MARKER_WITH.search(nxt)
                    or _SCHEMA_MARKER_NAMED.search(nxt)
                    or "{" in nxt):
                texts.append(nxt)
    for text in texts:
        if ext == "csv":
            cols = _schema_list(text, _CSV_MARKERS)
            if cols:
                return {"csv_columns": cols}
        else:
            keys = _schema_list(text, _JSON_MARKERS) \
                or _schema_json_object(text)
            if keys:
                return {"json_keys": keys}
    return None


def extract_deliverables(instruction):
    """File paths the instruction asks to produce (stable order, de-duplicated).

    A deliverable gains a "schema" entry ({"csv_columns": [...]} or
    {"json_keys": [...]}) only when the instruction explicitly declares
    that schema near the file (PL-C02 feeding PL-C10's mirror check).
    """
    found = []
    sentences = split_clauses(instruction)
    for sent in sentences:
        files = _FILE_TOKEN.findall(sent)
        if not files:
            continue
        if _WRITE_VERB.search(sent) or re.search(r"(?i)\b(to|as|into|at)\b", sent):
            for f in files:
                if f not in found:
                    found.append(f)
    if not found:  # fall back: any mentioned file is a candidate deliverable
        for f in _FILE_TOKEN.findall(instruction or ""):
            if f not in found:
                found.append(f)
    deliverables = []
    for f in found:
        entry = {"path": f}
        schema = _extract_schema(f, sentences)
        if schema:
            entry["schema"] = schema
        deliverables.append(entry)
    return deliverables


def extract_requirements(instruction, documents=None):
    """Requirement list: each item names the applied requirement, its source
    clause, and the value/unit it carries where one is stated."""
    requirements = []
    n = 0

    def add(kind, text, clause, value=None, unit=None, source="instruction"):
        nonlocal n
        n += 1
        requirements.append({"id": f"R{n}", "kind": kind, "text": text,
                             "clause": clause, "value": value, "unit": unit,
                             "source": source})
    for d in extract_deliverables(instruction):
        add("deliverable", f"Produce the file {d['path']}",
            _clause_of(instruction, d["path"]), value=d["path"])
    for clause in split_clauses(instruction):
        if _CONSTRAINT_WORD.search(clause):
            m = _NUMBER_UNIT.search(clause)
            add("constraint", clause[:300], clause,
                value=float(m.group(1)) if m else None,
                unit=(m.group(2).strip() if m and m.group(2) else None))
        elif _FORMAT_WORD.search(clause):
            add("format", clause[:300], clause)
    for conflict in scan_conflicts(documents or {}):
        add("conflict", f"Conflicting values for '{conflict['key']}': "
                        f"{conflict['first']['value']} ({conflict['first']['doc']}) vs "
                        f"{conflict['other']['value']} ({conflict['other']['doc']}) — "
                        "resolve before use; the newer/explicit revision wins only "
                        "when the task says so",
            clause="", source="digest-conflict-scan")
    return requirements


def _clause_of(text, needle):
    for clause in split_clauses(text):
        if needle in clause:
            return clause[:300]
    return ""


def render_requirements_md(requirements, digest, conflicts):
    """The formal requirements artifact (design §3: a deliverable in itself)."""
    out = ["# Requirements — extracted and applied by the harness (stage 1)",
           "",
           "Every applied requirement is listed with its source clause and, "
           "where the task states one, its value. This file is checked by "
           "Gate D together with the task deliverables.",
           "",
           "## Input digest"]
    for d in digest:
        out.append(f"- {d['name']}: {d['chars']} chars, {d['clauses']} clauses, "
                   f"sha256[:12]={d['sha256_12']}"
                   + (f", headings: {'; '.join(d['headings'][:5])}" if d['headings'] else ""))
    out += ["", "## Document conflicts (stale-revision scan)"]
    if conflicts:
        for c in conflicts:
            out.append(f"- {c['key']}: {c['first']['value']} in {c['first']['doc']} "
                       f"vs {c['other']['value']} in {c['other']['doc']}")
    else:
        out.append("- none detected")
    out += ["", "## Requirements"]
    for r in requirements:
        line = f"- [{r['id']}] ({r['kind']}) {r['text']}"
        if r.get("value") is not None and r["kind"] != "deliverable":
            line += f" — value: {r['value']}" + (f" {r['unit']}" if r.get("unit") else "")
        if r.get("clause"):
            line += f"\n  - source clause: \"{r['clause']}\""
        out.append(line)
    return "\n".join(out) + "\n"


# --- PL-C03 dispatch classification -------------------------------------------
# Deterministic rule table over deliverable kinds + instruction keywords.
# No task-name-specific rules: only the deliverable file kinds the
# instruction asks for and generic engineering/judgement keywords.
_TYPE_RULES = [
    ("rubric", [r"\brubric\b", r"\bscoring criteria\b",
                r"\bgrading criteria\b", r"\bmarking scheme\b",
                r"\bscore (each|every|the)\b[^.]{0,60}\bcriteria\b"]),
    ("world", [r"\bsimulat\w*\b", r"\bdigital twin\b", r"\bwhat-if\b",
               r"\bscenario (model|analysis|simulation)\b",
               r"\bmodel the (behaviour|behavior|dynamics|system)\b"]),
    ("checks-judge", [r"\bjudge\b", r"\bevaluate whether\b",
                      r"\bassess whether\b", r"\bdetermine whether\b",
                      r"\bverify whether\b", r"\bdecide whether\b",
                      r"\bpass/fail judgement\b", r"\bpass/fail judgment\b"]),
]
_FIELD_KEYWORDS = [
    ("mechanical", ["torque", "gear", "shaft", "bearing", "rpm", "flywheel",
                    "vibration", "belt drive", "piston", "crankshaft"]),
    ("electrical", ["voltage", "current", "circuit", "resistor", "capacitor",
                    "transformer", "ampacity", "conductor", "impedance",
                    "three-phase"]),
    ("civil", ["drainage", "culvert", "roadway", "pavement", "runoff",
               "grading", "stormwater", "sewer", "embankment"]),
    ("structural", ["beam", "column", "deflection", "foundation",
                    "bending moment", "shear force", "truss", "slab",
                    "reinforced concrete"]),
]
_MEMO_WORD = re.compile(r"(?i)\b(memo|memorandum|briefing note)\b")


def classify_dispatch(instruction, deliverables=None):
    """PL-C03: classify a task into {"type", "field"} for dispatch.

    type ∈ {checks, checks-judge, rubric, world} — first matching rule in
    _TYPE_RULES order wins, default "checks".
    field ∈ {mechanical, electrical, civil, structural, memo, other} — the
    field with the most distinct keyword hits wins (ties break by the
    _FIELD_KEYWORDS order); with no field hits, a memo deliverable/keyword
    gives "memo", otherwise "other".
    """
    text = instruction or ""
    low = text.lower()
    task_type = "checks"
    for name, patterns in _TYPE_RULES:
        if any(re.search(p, low) for p in patterns):
            task_type = name
            break
    best_field, best_hits = None, 0
    for field, keywords in _FIELD_KEYWORDS:
        hits = sum(1 for kw in keywords if kw in low)
        if hits > best_hits:
            best_field, best_hits = field, hits
    if best_field is not None:
        field = best_field
    elif _MEMO_WORD.search(text):
        field = "memo"
    else:
        field = "other"
    return {"type": task_type, "field": field}


def build_clause_index(instruction, documents=None):
    docs = [{"id": f"instruction#{i}", "text": c}
            for i, c in enumerate(split_clauses(instruction))]
    for name in sorted(documents or {}):
        docs += [{"id": f"{name}#{i}", "text": c}
                 for i, c in enumerate(split_clauses(documents[name]))]
    return BM25Index(docs)


def search_clauses(index, query, k=5):
    return index.search(query, k=k)
