"""Internal utilities shared across specification submodules."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import tomli_w

CURRENT_SPEC_VERSION = "0.1.0"
"""Version of the MODFLOW 6 specification."""


@dataclass(frozen=True)
class ValidationIssue:
    check: str
    subject: str
    message: str


def raise_on_issues(label: str, issues: Sequence[ValidationIssue]) -> None:
    if issues:
        lines = [f"- [{i.check}] {i.subject}: {i.message}" for i in issues]
        raise ValueError(f"{label} failed ({len(issues)} issues):\n" + "\n".join(lines))


_TOML_ARRAY_RE = re.compile(r"^(.* = )\[\n((?:    .*,\n)+)\]$", re.MULTILINE)
_MAX_LINE_LENGTH = 100


def dump_toml(data: dict[str, Any]) -> str:
    """Write TOML with each array on one line if it fits."""

    def _join(match: re.Match[str]) -> str:
        items = [line.strip().removesuffix(",") for line in match[2].splitlines()]
        joined = f"{match[1]}[{', '.join(items)}]"
        return joined if len(joined) <= _MAX_LINE_LENGTH else match[0]

    return _TOML_ARRAY_RE.sub(_join, tomli_w.dumps(to_toml_safe(data)))


def to_toml_safe(value: Any) -> Any:
    if isinstance(value, tuple):
        return [to_toml_safe(v) for v in value]
    if isinstance(value, list):
        return [to_toml_safe(v) for v in value]
    if isinstance(value, dict):
        scalars = {
            k: to_toml_safe(v) for k, v in value.items() if not isinstance(v, (dict, list, tuple))
        }
        lists = {k: to_toml_safe(v) for k, v in value.items() if isinstance(v, (list, tuple))}
        tables = {k: to_toml_safe(v) for k, v in value.items() if isinstance(v, dict)}
        return {**scalars, **lists, **tables}
    return value
