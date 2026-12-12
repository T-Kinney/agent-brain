"""Rollback switches. ``BRAIN_NO_<FEATURE>=1`` restores the previous behaviour (SPEC P11)."""
import os


def off(feature):
    """True when ``BRAIN_NO_<FEATURE>=1`` is set. Feature names are case-insensitive."""
    return os.environ.get("BRAIN_NO_%s" % str(feature).strip().upper()) == "1"
