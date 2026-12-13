"""Deterministic verification gates A, B, C and D (design §3-§4).

Gate A — dimension / unit / SI consistency of named quantities.
Gate B — per-calculation-step checks: unit algebra (via Gate A conversion),
         domain range table (ranges.json, provisional), sign, conservation.
Gate C — harness-side comparator for two independently derived values of
         the same quantity (unit compatibility + numeric agreement).
Gate D — deliverables actually exist at the required path/name/format,
         non-empty and format-sane. Pure filesystem logic (the serve loop
         mirrors the same check inside the task container before finishing).

All verdicts are plain dicts: {"gate": "A"|"B"|"D", "pass": bool,
"issues": [str], "details": [...]}. No model involved — fully testable.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re

# --- unit algebra -----------------------------------------------------------
# dimension vector order: (length m, mass kg, time s, current A, temperature K,
# amount mol, luminous cd)
_BASE = {
    "m": ((1, 0, 0, 0, 0, 0, 0), 1.0),
    "kg": ((0, 1, 0, 0, 0, 0, 0), 1.0),
    "g": ((0, 1, 0, 0, 0, 0, 0), 1e-3),
    "tonne": ((0, 1, 0, 0, 0, 0, 0), 1e3),
    "s": ((0, 0, 1, 0, 0, 0, 0), 1.0),
    "min": ((0, 0, 1, 0, 0, 0, 0), 60.0),
    "h": ((0, 0, 1, 0, 0, 0, 0), 3600.0),
    "A": ((0, 0, 0, 1, 0, 0, 0), 1.0),
    "K": ((0, 0, 0, 0, 1, 0, 0), 1.0),
    "mol": ((0, 0, 0, 0, 0, 1, 0), 1.0),
    "cd": ((0, 0, 0, 0, 0, 0, 1), 1.0),
    "N": ((1, 1, -2, 0, 0, 0, 0), 1.0),
    "Pa": ((-1, 1, -2, 0, 0, 0, 0), 1.0),
    "J": ((2, 1, -2, 0, 0, 0, 0), 1.0),
    "W": ((2, 1, -3, 0, 0, 0, 0), 1.0),
    "V": ((2, 1, -3, -1, 0, 0, 0), 1.0),
    "ohm": ((2, 1, -3, -2, 0, 0, 0), 1.0),
    "Ω": ((2, 1, -3, -2, 0, 0, 0), 1.0),
    "Hz": ((0, 0, -1, 0, 0, 0, 0), 1.0),
    "rpm": ((0, 0, -1, 0, 0, 0, 0), 2.0 * math.pi / 60.0),
    "L": ((3, 0, 0, 0, 0, 0, 0), 1e-3),
    "degC": ((0, 0, 0, 0, 1, 0, 0), 1.0),  # interval scale; offset handled in convert()
    "1": ((0, 0, 0, 0, 0, 0, 0), 1.0),
    "%": ((0, 0, 0, 0, 0, 0, 0), 0.01),
}
_PREFIX = {"k": 1e3, "M": 1e6, "G": 1e9, "c": 1e-2, "m": 1e-3, "u": 1e-6, "µ": 1e-6, "n": 1e-9}
_PREFIXABLE = {"m", "g", "s", "A", "Pa", "W", "J", "N", "V", "Hz", "L", "ohm", "Ω"}
_TOKEN_RE = re.compile(r"([A-Za-zµΩ%]+)(?:\^(-?\d+))?")


def _lookup(name):
    if name in _BASE:
        return _BASE[name]
    if len(name) > 1 and name[0] in _PREFIX and name[1:] in _PREFIXABLE:
        dims, scale = _BASE[name[1:]]
        return dims, scale * _PREFIX[name[0]]
    raise ValueError(f"unknown unit: {name!r}")


_UNIT_TOKEN = re.compile(r"\s*([A-Za-zµΩ%]+|[*/()^]|-?\d+)")


def parse_unit(expr):
    """Parse 'kg/m^3', 'N*m', 'kW', 'W/(m*K)' -> (dims tuple, scale to SI).

    Proper left-to-right unit algebra with parentheses: a '/' inverts the
    whole following factor or parenthesised group. Returns (dims, scale).
    Raises ValueError on unknown/malformed units.
    """
    if expr is None:
        raise ValueError("unit is None")
    text = str(expr).strip().replace("·", "*")
    if text in ("", "1", "-"):
        return (0, 0, 0, 0, 0, 0, 0), 1.0
    tokens, pos = [], 0
    while pos < len(text):
        m = _UNIT_TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise ValueError(f"malformed unit: {expr!r}")
        tokens.append(m.group(1))
        pos = m.end()
    state = {"i": 0}

    def peek():
        return tokens[state["i"]] if state["i"] < len(tokens) else None

    def take():
        tok = peek()
        state["i"] += 1
        return tok

    def parse_expr():
        dims, scale = parse_term()
        while peek() in ("*", "/"):
            op = take()
            d2, s2 = parse_term()
            sign = 1 if op == "*" else -1
            dims = tuple(a + sign * b for a, b in zip(dims, d2))
            scale *= s2 ** sign
        return dims, scale

    def parse_term():
        tok = take()
        if tok == "(":
            dims, scale = parse_expr()
            if take() != ")":
                raise ValueError(f"unbalanced parenthesis in unit: {expr!r}")
        elif tok is not None and re.fullmatch(r"[A-Za-zµΩ%]+", tok):
            dims, scale = _lookup(tok)
        else:
            raise ValueError(f"malformed unit factor: {tok!r} in {expr!r}")
        if peek() == "^":
            take()
            exp_tok = take()
            if exp_tok is None or not re.fullmatch(r"-?\d+", exp_tok):
                raise ValueError(f"bad exponent in unit: {expr!r}")
            power = int(exp_tok)
            dims = tuple(d * power for d in dims)
            scale = scale ** power
        return dims, scale

    dims, scale = parse_expr()
    if state["i"] != len(tokens):
        raise ValueError(f"malformed unit: {expr!r}")
    return dims, scale


def convert(value, from_unit, to_unit):
    """Convert `value` between compatible units. Raises ValueError if dims differ."""
    d_from, s_from = parse_unit(from_unit)
    d_to, s_to = parse_unit(to_unit)
    if d_from != d_to:
        raise ValueError(f"dimension mismatch: {from_unit!r} vs {to_unit!r}")
    v = float(value)
    if str(from_unit).strip() == "degC" and str(to_unit).strip() == "K":
        return v + 273.15
    if str(from_unit).strip() == "K" and str(to_unit).strip() == "degC":
        return v - 273.15
    return v * s_from / s_to


def dimensions_of(unit):
    return parse_unit(unit)[0]


# --- Gate A -----------------------------------------------------------------
def check_gate_a(quantities):
    """quantities: [{"name", "value", "unit", "expected_unit"? , "expected_dims"?}]

    Passes when every unit parses, the value is finite, and — when an expected
    unit/dimension is given — the dimensions agree. Details carry SI values.
    """
    issues, details = [], []
    for q in quantities or []:
        name = q.get("name", "?")
        try:
            dims, scale = parse_unit(q.get("unit"))
        except (ValueError, TypeError) as exc:
            issues.append(f"{name}: {exc}")
            continue
        value = q.get("value")
        if not isinstance(value, (int, float)) or isinstance(value, bool) \
                or not math.isfinite(value):
            issues.append(f"{name}: value is not a finite number: {value!r}")
            continue
        si_value = float(value) * scale
        if str(q.get("unit")).strip() == "degC":
            si_value = float(value) + 273.15  # SI value in K
        expected = q.get("expected_unit")
        if expected:
            try:
                e_dims, _ = parse_unit(expected)
            except ValueError as exc:
                issues.append(f"{name}: expected unit invalid: {exc}")
                continue
            if e_dims != dims:
                issues.append(
                    f"{name}: dimension mismatch — {q.get('unit')} has dims {dims}, "
                    f"expected {expected} dims {e_dims}")
                continue
        if q.get("expected_dims") is not None and tuple(q["expected_dims"]) != dims:
            issues.append(f"{name}: dims {dims} != expected {tuple(q['expected_dims'])}")
            continue
        details.append({"name": name, "unit": q.get("unit"), "dims": dims,
                        "si_value": si_value})
    return {"gate": "A", "pass": not issues, "issues": issues, "details": details}


# --- Gate B -----------------------------------------------------------------
def load_ranges(path=None):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "ranges.json")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data.get("domains", {})


_SIGN_OK = {
    "positive": lambda v: v > 0,
    "nonnegative": lambda v: v >= 0,
    "negative": lambda v: v < 0,
    "nonpositive": lambda v: v <= 0,
}


def check_gate_b(step, ranges=None):
    """One calculation step:
    {"name", "domain", "quantity", "value", "unit",
     "expected_sign"?, "conservation"?: {"inputs": x, "outputs": y, "tol_rel": 0.01}}

    Checks: unit algebra (value converted to the range table's unit), range,
    sign (explicit expected_sign wins over the table's), conservation balance.
    Unknown domain/quantity is an issue only when a range check was requested
    via domain+quantity; sign/conservation still run.
    """
    ranges = load_ranges() if ranges is None else ranges
    issues, details = [], []
    name = step.get("name", step.get("quantity", "?"))
    value, unit = step.get("value"), step.get("unit")
    domain, quantity = step.get("domain"), step.get("quantity")
    entry = None
    if domain and quantity:
        entry = (ranges.get(domain) or {}).get(quantity)
        if entry is None:
            issues.append(f"{name}: no range entry for {domain}/{quantity} "
                          "(add it to ranges.json; provisional table)")
    numeric = isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)
    if not numeric:
        issues.append(f"{name}: value is not a finite number: {value!r}")
    value_in_table_unit = None
    if entry is not None and numeric:
        try:
            value_in_table_unit = convert(value, unit or entry["unit"], entry["unit"])
        except (ValueError, TypeError) as exc:
            issues.append(f"{name}: unit algebra failed: {exc}")
        if value_in_table_unit is not None:
            details.append({"name": name, "value_in_range_unit": value_in_table_unit,
                            "range_unit": entry["unit"]})
            if not (entry["min"] <= value_in_table_unit <= entry["max"]):
                issues.append(
                    f"{name}: {value_in_table_unit} {entry['unit']} outside range "
                    f"[{entry['min']}, {entry['max']}] for {domain}/{quantity}")
    sign = step.get("expected_sign") or (entry or {}).get("sign")
    if sign and numeric:
        check = _SIGN_OK.get(sign)
        probe = value_in_table_unit if value_in_table_unit is not None else value
        if check is None:
            issues.append(f"{name}: unknown expected_sign {sign!r}")
        elif not check(probe):
            issues.append(f"{name}: sign check failed — {probe} is not {sign}")
    cons = step.get("conservation")
    if cons:
        tol = float(cons.get("tol_rel", 0.01))
        ins, outs = float(cons["inputs"]), float(cons["outputs"])
        denom = max(abs(ins), abs(outs), 1e-12)
        rel = abs(ins - outs) / denom
        details.append({"name": name, "conservation_rel_error": rel})
        if rel > tol:
            issues.append(
                f"{name}: conservation violated — inputs {ins} vs outputs {outs} "
                f"(rel. error {rel:.4g} > tol {tol})")
    return {"gate": "B", "pass": not issues, "issues": issues, "details": details}


# --- Gate C -----------------------------------------------------------------
DEFAULT_GATE_C_REL_TOL = 1e-4


def gate_c_rel_tol(path=None):
    """Relative tolerance for Gate C, from ranges.json's "gate_c" section
    (falling back to DEFAULT_GATE_C_REL_TOL when unset/unreadable)."""
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "ranges.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        tol = float((data.get("gate_c") or {}).get("rel_tol",
                                                   DEFAULT_GATE_C_REL_TOL))
        return tol if tol > 0 else DEFAULT_GATE_C_REL_TOL
    except (OSError, ValueError, TypeError):
        return DEFAULT_GATE_C_REL_TOL


def check_gate_c(comparison, rel_tol=None):
    """Gate C harness-side comparator (PL-C07): two independently derived
    values for the SAME quantity must agree.

    comparison: {"name", "value_a", "value_b", "unit_a", "unit_b"}
    Units are checked for compatibility with the Gate A dimension machinery
    (both values are converted into unit_a's frame before comparing) and the
    numbers must agree within rel_tol (relative to the larger magnitude;
    two exact zeros agree). The independence of the two derivations is the
    model's duty (system prompt VERIFY step); this comparator is the
    deterministic verdict on the pair it submits.
    """
    if rel_tol is None:
        rel_tol = gate_c_rel_tol()
    issues, details = [], []
    name = (comparison or {}).get("name", "?")
    va, vb = comparison.get("value_a"), comparison.get("value_b")
    ua = comparison.get("unit_a") or "1"
    ub = comparison.get("unit_b") or "1"
    numeric = all(isinstance(v, (int, float)) and not isinstance(v, bool)
                  and math.isfinite(v) for v in (va, vb))
    if not numeric:
        issues.append(f"{name}: values are not finite numbers: "
                      f"{va!r} vs {vb!r}")
        return {"gate": "C", "pass": False, "issues": issues, "details": details}
    try:
        dims_a, _ = parse_unit(ua)
        dims_b, _ = parse_unit(ub)
    except (ValueError, TypeError) as exc:
        issues.append(f"{name}: unit parse failed: {exc}")
        return {"gate": "C", "pass": False, "issues": issues, "details": details}
    if dims_a != dims_b:
        issues.append(f"{name}: unit/dimension mismatch — {ua} has dims "
                      f"{dims_a}, {ub} has dims {dims_b}")
        return {"gate": "C", "pass": False, "issues": issues, "details": details}
    try:
        vb_in_a = convert(vb, ub, ua)
    except (ValueError, TypeError) as exc:
        issues.append(f"{name}: unit conversion failed: {exc}")
        return {"gate": "C", "pass": False, "issues": issues, "details": details}
    denom = max(abs(float(va)), abs(vb_in_a), 1e-12)
    rel = abs(float(va) - vb_in_a) / denom
    details.append({"name": name, "value_a": va, "unit_a": ua,
                    "value_b_in_unit_a": vb_in_a, "unit_b": ub,
                    "rel_error": rel, "rel_tol": rel_tol})
    if rel > rel_tol:
        issues.append(
            f"{name}: independent paths disagree — {va} {ua} vs {vb} {ub} "
            f"(rel. error {rel:.4g} > tol {rel_tol})")
    return {"gate": "C", "pass": not issues, "issues": issues,
            "details": details}


# --- Gate D -----------------------------------------------------------------
_FORMAT_BY_EXT = {
    ".json": "json", ".csv": "csv", ".md": "text", ".txt": "text",
    ".html": "text", ".xml": "text", ".yaml": "text", ".yml": "text",
}


def _format_ok(path, fmt, data: bytes):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return fmt in (None, "binary"), "not utf-8 text"
    if fmt == "json":
        try:
            json.loads(text)
            return True, ""
        except ValueError as exc:
            return False, f"invalid JSON: {exc}"
    if fmt == "csv":
        try:
            rows = list(csv.reader(io.StringIO(text)))
            return (len(rows) >= 1 and len(rows[0]) >= 1), "csv has no header row"
        except csv.Error as exc:
            return False, f"invalid CSV: {exc}"
    return True, ""


def _schema_issues(rel, fmt, data, schema):
    """PL-C10 format mirror check (redesign 2026-12-13 §3.2): when the
    task declared a deliverable schema, the shipped file must mirror it —
    CSV header ⊇ declared columns, JSON top-level keys ⊇ declared keys,
    under strict parsing. No schema (or a schema for another format) means
    no check: Gate D must never invent a failure."""
    if not isinstance(schema, dict) or not schema:
        return []
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return []  # the format check already reports non-text content
    issues = []
    csv_columns = schema.get("csv_columns")
    if csv_columns and fmt == "csv":
        try:
            rows = list(csv.reader(io.StringIO(text), strict=True))
        except csv.Error as exc:
            return [f"deliverable schema check failed: {rel}: "
                    f"strict CSV parse error: {exc}"]
        header = [h.strip() for h in rows[0]] if rows else []
        missing = [c for c in csv_columns if c not in header]
        if missing:
            issues.append(
                f"deliverable schema mismatch: {rel}: missing CSV columns "
                f"{missing} (header is {header})")
    json_keys = schema.get("json_keys")
    if json_keys and fmt == "json":
        try:
            obj = json.loads(text)
        except ValueError:
            return issues  # the format check already reports invalid JSON
        if not isinstance(obj, dict):
            issues.append(
                f"deliverable schema mismatch: {rel}: JSON top level is "
                f"not an object, declared keys {json_keys} cannot be present")
        else:
            missing = [k for k in json_keys if k not in obj]
            if missing:
                issues.append(
                    f"deliverable schema mismatch: {rel}: missing JSON keys "
                    f"{missing} (top-level keys are {sorted(obj)})")
    return issues


def check_gate_d(root, deliverables):
    """deliverables: [{"path": rel-or-abs, "format"?, "min_bytes"?, "schema"?}]

    Deterministic existence/format confirmation. This is the local-filesystem
    implementation used by tests and by the partial-answer writer; the serve
    loop performs the identical check inside the task container (via
    container_check_script below, generated from this same module).
    """
    issues, details = [], []
    for d in deliverables or []:
        rel = d["path"]
        path = rel if os.path.isabs(rel) else os.path.join(root, rel)
        fmt = d.get("format") or _FORMAT_BY_EXT.get(os.path.splitext(rel)[1].lower())
        if not os.path.isfile(path):
            issues.append(f"missing deliverable: {rel}")
            details.append({"path": rel, "exists": False})
            continue
        data = open(path, "rb").read()
        size = len(data)
        entry = {"path": rel, "exists": True, "size": size, "format": fmt}
        if size == 0:
            issues.append(f"empty deliverable: {rel}")
        elif size < int(d.get("min_bytes", 1)):
            issues.append(f"deliverable too small: {rel} ({size} bytes)")
        else:
            ok, why = _format_ok(path, fmt, data)
            if not ok:
                issues.append(f"deliverable format invalid: {rel}: {why}")
            else:
                entry["format_ok"] = True
                schema_issues = _schema_issues(rel, fmt, data, d.get("schema"))
                if schema_issues:
                    issues.extend(schema_issues)
                elif d.get("schema"):
                    entry["schema_ok"] = True
        details.append(entry)
    return {"gate": "D", "pass": not issues, "issues": issues, "details": details}


def container_check_script(deliverables):
    """The Gate D check as a self-contained python script for the task
    container (serve.py runs it via `python3 -c`). Mirrors check_gate_d:
    existence/size, JSON validity, and — when a deliverable carries a
    declared schema — the PL-C10 mirror check on the actual bytes.

    The script is embedded in a double-quoted shell string by the caller,
    so it must contain NO double quotes, dollar signs or backticks; all
    literals below are single-quoted on purpose.
    """
    import base64 as _b64
    payload = _b64.b64encode(json.dumps(deliverables).encode()).decode()
    lines = [
        "import base64,csv,io,json,os",
        f"ds=json.loads(base64.b64decode('{payload}'))",
        "root=os.getcwd()",
        "out=[]",
        "for d in ds:",
        " p=d['path']",
        " fp=p if os.path.isabs(p) else os.path.join(root,p)",
        " e=os.path.isfile(fp)",
        " s=os.path.getsize(fp) if e else 0",
        " ok=e and s>0",
        " iss=[]",
        " if ok and p.endswith('.json'):",
        "  try: json.loads(open(fp,encoding='utf-8').read())",
        "  except Exception: ok=False",
        " sch=d.get('schema') or {}",
        " if ok and sch:",
        "  try:",
        "   txt=open(fp,encoding='utf-8').read()",
        "   if sch.get('csv_columns'):",
        "    rows=list(csv.reader(io.StringIO(txt),strict=True))",
        "    hdr=[h.strip() for h in rows[0]] if rows else []",
        "    miss=[c for c in sch['csv_columns'] if c not in hdr]",
        "    if miss: ok=False; iss.append('missing CSV columns: '+', '.join(miss))",
        "   if sch.get('json_keys'):",
        "    obj=json.loads(txt)",
        "    if not isinstance(obj,dict): ok=False; iss.append('JSON top level is not an object')",
        "    else:",
        "     miss=[k for k in sch['json_keys'] if k not in obj]",
        "     if miss: ok=False; iss.append('missing JSON keys: '+', '.join(miss))",
        "  except Exception as exc: ok=False; iss.append('schema check failed: '+str(exc))",
        " out.append({'path':p,'exists':e,'size':s,'format_ok':bool(ok),'issues':iss})",
        "bad=[x for x in out if not x['format_ok']]",
        "issues=[(x['path']+': '+'; '.join(x['issues'])) if x['issues'] else x['path'] for x in bad]",
        "print(json.dumps({'gate':'D','pass':not bad,'issues':issues,'details':out}))",
    ]
    return "\n".join(lines)


def partial_content(deliverable, assumptions, reason):
    """Content for a partial-answer deliverable (design §5: never submit zero).

    Assumptions are stated explicitly inside the file itself.
    """
    fmt = deliverable.get("format") or _FORMAT_BY_EXT.get(
        os.path.splitext(deliverable["path"])[1].lower())
    lines = [f"PARTIAL ANSWER — produced because the run ended early ({reason}).",
             "Assumptions (explicit, unverified):"]
    lines += [f"- {a}" for a in assumptions] or ["- none recorded"]
    if fmt == "json":
        return json.dumps({"partial": True, "reason": reason,
                           "assumptions": list(assumptions)}, indent=2) + "\n"
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["note", "reason", "assumptions"])
        w.writerow(["PARTIAL ANSWER", reason, "; ".join(assumptions)])
        return buf.getvalue()
    return "\n".join(lines) + "\n"


def write_partial_deliverables(root, deliverables, assumptions, reason):
    """Create any missing deliverable as a partial answer; returns paths written."""
    written = []
    for d in deliverables or []:
        rel = d["path"]
        path = rel if os.path.isabs(rel) else os.path.join(root, rel)
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            continue
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(partial_content(d, assumptions, reason))
        written.append(rel)
    return written
