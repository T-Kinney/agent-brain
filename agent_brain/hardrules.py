"""Declarative hard rules and the preflight gate.

``data/hard_rules.json`` lists machine-checkable preconditions (allowed transport,
required attachment, agent allow-list, small declarative predicates). ``brain
preflight --action <action>`` exits non-zero with the rule id and the reason when
one is violated. Compact summaries are pinned on ``brain turn`` so a session sees
the constraints even when recall is capped or delta-hidden.
"""
import json
import re
from pathlib import Path

from .flags import off
from .text import tok

PIN_TOKENS = 60
PIN_WORDS = 12
_MAX_PATTERN = 200


def empty_rules():
    return {"version": 1, "updated": None, "rules": []}


def load(path):
    doc = empty_rules()
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return doc
    except OSError as exc:
        doc["_error"] = "unreadable: %s" % exc
        return doc
    try:
        data = json.loads(raw)
    except ValueError:
        doc["_error"] = "invalid JSON"
        return doc
    if not isinstance(data, dict):
        doc["_error"] = "expected a JSON object"
        return doc
    rules = data.get("rules") if isinstance(data.get("rules"), list) else []
    doc["version"] = int(data.get("version") or 1)
    doc["updated"] = data.get("updated")
    doc["rules"] = [r for r in rules if isinstance(r, dict) and r.get("id")]
    return doc


def save(path, doc):
    from .core import now_iso
    from . import store
    out = empty_rules()
    out["version"] = int(doc.get("version") or 1)
    out["updated"] = now_iso()
    out["rules"] = list(doc.get("rules") or [])
    store.atomic_write_json(path, out)
    return out


def active_rules(doc):
    return [r for r in doc.get("rules") or [] if str(r.get("status") or "active") == "active"]


def render_pin(path):
    """One compact HARD line, or None when there is nothing to pin.

    Summaries are shortened so the line stays small. Every rule id is kept even
    when that pushes the line past the pin budget: the ids are the constraint.
    """
    if off("HARD"):
        return None
    doc = load(path)
    rules = active_rules(doc)
    if not rules or doc.get("_error"):
        return None

    def short(rule):
        words = " ".join(str(rule.get("summary") or "").split()).split()
        summary = " ".join(words[:PIN_WORDS])
        return ("%s %s" % (rule["id"], summary)).strip()

    line = "HARD: " + " \u00b7 ".join(short(r) for r in rules)
    if tok(line) <= PIN_TOKENS:
        return line
    return "HARD: " + " ".join(str(r["id"]) for r in rules)


def _norm(value):
    return " ".join(str(value or "").split()).lower()


def _applies(rule, action):
    actions = [_norm(a) for a in (rule.get("actions") or []) if _norm(a)]
    return not actions or _norm(action) in actions


def file_ready(path):
    """True when path is a non-empty file. Does not read or return the contents."""
    if not str(path or "").strip():
        return False, "required attachment missing"
    p = Path(path).expanduser()
    if not p.is_file():
        return False, "required attachment not found: %s" % path
    try:
        size = p.stat().st_size
    except OSError as exc:
        return False, "required attachment unreadable: %s" % exc
    if size <= 0:
        return False, "required attachment is empty: %s" % path
    return True, ""


def _check_predicate(pred, ctx, agent):
    if not isinstance(pred, dict):
        return False, "predicate is not an object"
    op = str(pred.get("op") or "")
    field = str(pred.get("field") or "")
    value = ctx.get(field, "")
    if op == "equals":
        allowed = [str(v) for v in (pred.get("values") or [])]
        if str(value).strip() not in allowed:
            return False, "field %s=%r not in %s" % (field, value, ", ".join(allowed) or "(empty)")
        return True, ""
    if op == "nonempty":
        if not str(value).strip():
            return False, "field %s is empty" % (field or "?")
        return True, ""
    if op == "file":
        return file_ready(value)
    if op == "agent":
        allowed = [str(a) for a in (pred.get("allow") or [])]
        if agent not in allowed:
            return False, "agent %s is not allowed (allowed: %s)" % (agent, ", ".join(allowed) or "none")
        return True, ""
    if op == "deny":
        denied = [str(v) for v in (pred.get("values") or [])]
        if str(value).strip() in denied:
            return False, "field %s=%r is denied" % (field, value)
        return True, ""
    if op == "regex":
        pattern = str(pred.get("pattern") or "")
        if not pattern or len(pattern) > _MAX_PATTERN:
            return False, "regex predicate needs a pattern of at most %d characters" % _MAX_PATTERN
        try:
            cre = re.compile(pattern)
        except re.error as exc:
            return False, "bad predicate pattern (%s)" % exc
        if cre.search(str(value)) is None:
            return False, "field %s does not match %s" % (field, pattern)
        return True, ""
    return False, "unknown predicate op %r" % op


def _transport(ctx):
    return ctx.get("transport") or ctx.get("channel") or ""


def check_rule(rule, ctx, agent):
    """Return a list of reason strings. Empty means the rule passed."""
    reasons = []
    allow = [_norm(x) for x in (rule.get("allow_transport") or []) if _norm(x)]
    if "allow_transport" in rule or allow:
        got = _norm(_transport(ctx))
        if not allow:
            reasons.append("transport allow-list is empty")
        elif not got:
            reasons.append("transport not provided (allowed: %s)" % ", ".join(allow))
        elif got not in allow:
            reasons.append("transport %r is not allowed (allowed: %s)" % (got, ", ".join(allow)))
    deny = [_norm(x) for x in (rule.get("deny_transport") or []) if _norm(x)]
    got = _norm(_transport(ctx))
    if deny and got and got in deny:
        reasons.append("transport %r is denied" % got)
    if rule.get("require_attachment"):
        ok, why = file_ready(ctx.get("attachment") or "")
        if not ok:
            reasons.append(why)
    allow_agents = [str(a) for a in (rule.get("allow_agents") or []) if str(a).strip()]
    if allow_agents and agent not in allow_agents:
        reasons.append("agent %s is not allowed (allowed: %s)" % (agent, ", ".join(allow_agents)))
    for pred in rule.get("predicates") or []:
        ok, why = _check_predicate(pred, ctx, agent)
        if not ok:
            reasons.append(why)
    return reasons


def evaluate(path, action, ctx, agent="main"):
    """Check every hard rule that applies to ``action``.

    Returns ``{ok, checked, violations, error}``. ``violations`` is a list of
    ``{id, reason}``. A corrupt config fails closed.
    """
    if off("PREFLIGHT"):
        return {"ok": True, "checked": 0, "violations": [], "skipped": True, "error": None}
    doc = load(path)
    if doc.get("_error"):
        return {"ok": False, "checked": 0, "violations": [
            {"id": "hard_rules.json", "reason": doc["_error"]}], "skipped": False, "error": doc["_error"]}
    violations = []
    checked = 0
    for rule in active_rules(doc):
        if not _applies(rule, action):
            continue
        checked += 1
        reasons = check_rule(rule, ctx, agent)
        if reasons:
            violations.append({"id": str(rule["id"]), "reason": "; ".join(reasons)})
    return {"ok": not violations, "checked": checked, "violations": violations,
            "skipped": False, "error": None}


def add_rule(path, summary, rule_id, actions=(), allow_transport=(), deny_transport=(),
             require_attachment=False, allow_agents=()):
    from .core import BrainError
    from .guards import secret_reason
    summary = " ".join(str(summary or "").split())
    if not summary:
        raise BrainError("hard-rule summary is empty")
    if secret_reason(summary):
        raise BrainError("looks like a secret; not stored")
    rule_id = str(rule_id or "").strip()
    if not re.match(r"^[a-z][a-z0-9-]{0,40}$", rule_id):
        raise BrainError("--id is required and must look like hr-publish-channel")
    doc = load(path)
    if doc.get("_error"):
        raise BrainError("hard_rules.json: %s" % doc["_error"])
    if any(r.get("id") == rule_id for r in doc["rules"]):
        raise BrainError("hard rule %s already exists" % rule_id)
    rule = {
        "id": rule_id,
        "summary": summary,
        "actions": [a for a in actions if str(a).strip()],
        "allow_transport": [t for t in allow_transport if str(t).strip()],
        "deny_transport": [t for t in deny_transport if str(t).strip()],
        "require_attachment": bool(require_attachment),
        "allow_agents": [a for a in allow_agents if str(a).strip()],
        "predicates": [],
        "status": "active",
    }
    # Omit empty transport lists so an add without --allow-transport does not fail closed.
    if not rule["allow_transport"]:
        del rule["allow_transport"]
    if not rule["deny_transport"]:
        del rule["deny_transport"]
    doc["rules"].append(rule)
    doc["version"] = int(doc.get("version") or 1) + 1
    save(path, doc)
    return rule


def remove_rule(path, rule_id):
    from .core import BrainError
    doc = load(path)
    if doc.get("_error"):
        raise BrainError("hard_rules.json: %s" % doc["_error"])
    kept = [r for r in doc["rules"] if r.get("id") != rule_id]
    if len(kept) == len(doc["rules"]):
        raise BrainError("no hard rule %s" % rule_id)
    doc["rules"] = kept
    doc["version"] = int(doc.get("version") or 1) + 1
    save(path, doc)
