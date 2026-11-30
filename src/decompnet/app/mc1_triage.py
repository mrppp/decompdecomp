"""Read-only MC1 triage and near-match queues.

This never changes project state. It classifies the functions already stored in a
project database and makes the small-diff pool easier to inspect. A classification
is evidence and confidence only: it cannot reopen, match, claim or score a function.
"""
from __future__ import annotations

import json
import re

CATEGORIES = ("game_logic", "watcom_runtime", "compiler_glue", "intentional_asm", "unknown")
BUCKETS = ("<=20", "21-100", ">100", "unbucketed")

_ASM_KEYS = ("asm_code", "asm_twin", "verified_assembly", "set_aside", "not_c")
_META_KEYS = ("asm_code", "asm_twin", "verified_assembly", "set_aside", "not_c",
              "reopened", "held", "sdk_identity", "fork_dispatch")
_RUNTIME = re.compile(
    r"\b(mem(?:cpy|move|set|cmp|chr|alloc|free)?|str(?:len|cmp|cpy|cat|chr|nlen|ncmp|ncat|str)"
    r"|malloc|free|realloc|calloc|printf|sprintf|snprintf|fprintf|puts|putchar|fgetc|fgetchar"
    r"|getchar|fopen|fclose|fread|fwrite|atoi|atol|abs|labs|qsort|bsearch|dos_[a-z0-9_]+)\b",
    re.I,
)
_GAME_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_AUTO_NAME = re.compile(r"^func_[0-9A-Fa-f]+$")


def _meta(row) -> dict:
    raw = row["meta"] if "meta" in row.keys() else None
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _flags(meta: dict) -> dict[str, bool]:
    return {key: bool(meta.get(key)) for key in _META_KEYS if meta.get(key)}


def classify(row) -> tuple[str, str, str]:
    """Conservative classification from stored evidence. Never infer from score alone."""
    meta = _meta(row)
    flags = _flags(meta)
    name = str(row["name"] or "")
    status = str(row["status"] or "")
    n_insns = row["n_insns"] if "n_insns" in row.keys() else None
    size = row["size"] if "size" in row.keys() else None
    best_source = row["best_source"] if "best_source" in row.keys() else None
    symbol = str(meta.get("symbol") or meta.get("demangled") or "")

    if status == "asm" or any(flags.get(k) for k in _ASM_KEYS):
        keys = [k for k in _ASM_KEYS if flags.get(k)]
        return ("intentional_asm", "high", "status=asm" if status == "asm" else "meta:" + ",".join(keys))
    if symbol and _RUNTIME.search(symbol):
        return ("watcom_runtime", "medium", "symbol:" + symbol[:80])
    if _RUNTIME.search(name) and not _AUTO_NAME.match(name):
        return ("watcom_runtime", "medium", "name:" + name[:80])
    if (_AUTO_NAME.match(name) and not symbol and not best_source
            and (n_insns is not None and n_insns <= 8 or size is not None and size <= 16)):
        return ("compiler_glue", "medium", "small unnamed function")
    if symbol and _GAME_NAME.match(symbol):
        return ("game_logic", "medium", "symbol:" + symbol[:80])
    if not _AUTO_NAME.match(name) and _GAME_NAME.match(name):
        return ("game_logic", "low", "name:" + name[:80])
    return ("unknown", "low", "no decisive evidence")


def summary(store) -> dict:
    """Status and triage category counts. Read-only."""
    rows = store.all(
        "SELECT id,name,status,best_score,n_insns,size,attempts,meta,best_source,unit,vram "
        "FROM functions WHERE gone_mark IS NULL"
    )
    statuses = {key: 0 for key in ("matched", "open", "asm", "nosource", "other")}
    categories = {key: 0 for key in CATEGORIES}
    for row in rows:
        status = str(row["status"] or "")
        statuses[status if status in statuses else "other"] += 1
        categories[classify(row)[0]] += 1
    return {"total": len(rows), "statuses": statuses, "categories": categories,
            "buckets": buckets(store)}


def buckets(store) -> dict[str, int]:
    """Open-function counts by difference bucket. Read-only."""
    rows = store.all("SELECT best_score FROM functions WHERE status='open' AND gone_mark IS NULL")
    counts = {key: 0 for key in BUCKETS}
    for row in rows:
        score = row["best_score"]
        if score is None:
            counts["unbucketed"] += 1
        elif score <= 20:
            counts["<=20"] += 1
        elif score <= 100:
            counts["21-100"] += 1
        else:
            counts[">100"] += 1
    return counts


def retry_state(attempts: list) -> tuple[str, int]:
    """Advisory retry state from recorded attempts only.

    Three consecutive non-improving attempts park the function. Saved C edits do
    not reset the streak because only attempt rows are considered.
    """
    streak = 0
    for row in attempts:  # queue passes newest first
        improved = row["score_improved"] if "score_improved" in row.keys() else None
        if improved:
            break
        streak += 1
    return ("stop" if streak >= 3 else "continue"), streak


def queue(store, bucket: str = "<=20", limit: int = 200) -> list[dict]:
    """A bounded near-match queue for one difference bucket. Read-only."""
    if bucket not in BUCKETS:
        raise ValueError(f"unknown MC1 bucket {bucket!r}")
    rows = store.all(
        "SELECT id,name,status,best_score,n_insns,size,attempts,meta,best_source,unit,vram "
        "FROM functions WHERE status='open' AND gone_mark IS NULL"
    )
    out = []
    for row in rows:
        score = row["best_score"]
        actual = ("unbucketed" if score is None else "<=20" if score <= 20
                  else "21-100" if score <= 100 else ">100")
        if actual != bucket:
            continue
        meta = _meta(row)
        category, confidence, evidence = classify(row)
        recent = store.all(
            "SELECT id,agent_id,score,compiled,via,created_at,score_improved FROM attempts "
            "WHERE function_id=? ORDER BY id DESC LIMIT 8", row["id"])
        state, streak = retry_state(recent)
        last = recent[0] if recent else None
        out.append({
            "id": row["id"],
            "name": row["name"],
            "status": row["status"],
            "score": score,
            "size": row["size"],
            "n_insns": row["n_insns"],
            "attempts": row["attempts"],
            "category": category,
            "confidence": confidence,
            "evidence": evidence,
            "source_present": bool(meta.get("source") or row["best_source"]),
            "best_source_present": bool(row["best_source"]),
            "unit": row["unit"],
            "vram": row["vram"],
            "meta_flags": _flags(meta),
            "compiler_hint": meta.get("compiler") or meta.get("toolchain") or "",
            "last_attempt": dict(last) if last else None,
            "retry_state": state,
            "non_improving_streak": streak,
        })
    out.sort(key=lambda r: (r["score"] is None, r["score"] or 0, r["name"] or ""))
    return out[:limit]
