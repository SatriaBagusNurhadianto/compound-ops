"""Central safety baseline: an org-wide policy file distributed
via $COMPOUNDOPS_SAFETY_BASELINE.

Two layers: read_only_extra (org-standard read probes — exact match, same
treatment as manifest read_only_commands) and deny (glob over the full
command line, enforced in EVERY mode, apply included). The deny check runs
before all mode logic, so manifests can tighten but never loosen: no
manifest field reaches it. A set-but-broken baseline is a loud error,
never silently ignored.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


class SafetyBaselineError(Exception):
    """Raised when a configured baseline cannot be loaded/parsed."""


@dataclass
class SafetyBaseline:
    version: str = ""
    read_only_extra: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)


def load_baseline() -> SafetyBaseline | None:
    """None when the env var is unset (feature off). Raises
    SafetyBaselineError when set but missing/unparseable/invalid."""
    value = os.environ.get("COMPOUNDOPS_SAFETY_BASELINE", "").strip()
    if not value:
        return None
    path = Path(value)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise SafetyBaselineError(
            f"safety baseline {value} unreadable ({exc}) — fix the file or "
            f"unset COMPOUNDOPS_SAFETY_BASELINE; a broken baseline is never "
            f"ignored silently") from exc
    if not isinstance(data, dict):
        raise SafetyBaselineError(f"safety baseline {value} must be a mapping")

    def str_list(key: str) -> list[str]:
        raw = data.get(key) or []
        if not isinstance(raw, list) or not all(
                isinstance(x, str) and x.strip() for x in raw):
            raise SafetyBaselineError(
                f"safety baseline {value}: '{key}' must be a list of "
                f"non-empty strings")
        return raw

    version = data.get("version", "")
    if not isinstance(version, str):
        raise SafetyBaselineError(
            f"safety baseline {value}: 'version' must be a string label")
    return SafetyBaseline(version=version,
                          read_only_extra=str_list("read_only_extra"),
                          deny=str_list("deny"))
