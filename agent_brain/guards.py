"""Write-time guardrails: secret scan, tag and entity rules."""
import re

from .text import BROAD_TAGS

_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?!\d)")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PW = re.compile(
    r"(?i)\b(?:password|passwd|passcode|pin code|pin|security answer|secret key|api key)\b\s*"
    r"(?:[:=]\s*\S+|is\s+(?!in\b|on\b|at\b|kept\b|stored\b|saved\b|the\b|a\b|written\b|in\s)\S+)"
)
_PROVIDER = [re.compile(p) for p in (
    r"\bsk-[A-Za-z0-9_-]{16,}",
    r"\bgh[pousr]_[A-Za-z0-9]{20,}",
    r"\bgithub_pat_[A-Za-z0-9_]{20,}",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    r"\bAIza[0-9A-Za-z_-]{30,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
)]
_LONG = re.compile(r"[A-Za-z0-9+/_=-]{32,}")
_BANK = re.compile(
    r"(?i)routing\D{0,25}\d{9}\D{0,60}account\D{0,25}\d{6,17}|account\D{0,25}\d{6,17}\D{0,60}routing\D{0,25}\d{9}"
)
_TAG = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
_ENTITY = re.compile(r"^[a-z][a-z0-9_]*:[a-z0-9][a-z0-9-]*$")


def luhn_ok(digits):
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def secret_reason(text):
    """Return a short reason if text looks like it contains a secret, else None."""
    if not text:
        return None
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            return "card number"
    if _SSN.search(text):
        return "ID number pattern"
    if _PW.search(text):
        return "password or PIN"
    for pattern in _PROVIDER:
        if pattern.search(text):
            return "API key or token"
    if _BANK.search(text):
        return "bank routing/account number"
    for m in _LONG.finditer(text):
        s = m.group()
        if any(c.isdigit() for c in s) and any(c.islower() for c in s) and any(c.isupper() for c in s):
            return "long token-like string"
    return None


def check_tags(tags):
    if not 1 <= len(tags) <= 4:
        return "need 1-4 narrow tags (e.g. --tags furnace,maintenance)"
    for t in tags:
        if not _TAG.match(t):
            return "bad tag '%s' (lowercase letters, digits and hyphens only)" % t
        if t in BROAD_TAGS:
            return ("tag '%s' is too broad (it would fire on everything); use a narrow tag like "
                    "'furnace' or express people with --entities person:<name>" % t)
    return None


def check_entities(entities):
    for e in entities:
        if not _ENTITY.match(e):
            return "bad entity '%s' (use kind:slug, e.g. person:maria or thing:blue-pickup)" % e
    return None
