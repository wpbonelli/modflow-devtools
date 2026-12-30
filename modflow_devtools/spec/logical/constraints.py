"""SQLite relational constraint loader, seeder, validator, and evaluator."""

from __future__ import annotations

import re
import sqlite3
import string
from collections.abc import Iterable
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from modflow_devtools.spec._common import ValidationIssue, raise_on_issues
from modflow_devtools.spec.formats.mf6_files import schema as files

if TYPE_CHECKING:
    from modflow_devtools.spec.formats.mf6_files.schema import Mf6FileSpecs
    from modflow_devtools.spec.logical.schema import LogicalSpec

Severity = Literal["error", "warning"]

DEFAULT_CONSTRAINTS_PATH = Path(__file__).parent / "constraints.sql"

STATIC_CATALOG_TABLES: tuple[str, ...] = (
    "model_spec",
    "model_dis_type",
    "exchange_spec",
    "role_impl",
    "obs_form",
    "apt_component",
)

_APT_FLOW_MAP: dict[str, str] = {
    "lkt": "gwf-lak",
    "lke": "gwf-lak",
    "sft": "gwf-sfr",
    "sfe": "gwf-sfr",
    "mwt": "gwf-maw",
    "mwe": "gwf-maw",
    "uzt": "gwf-uzf",
    "uze": "gwf-uzf",
}

_FORMATTER = string.Formatter()

_SQL_COMMENT = re.compile(r"--[^\n]*")
_SQL_STRING = re.compile(r"'([^']*)'")
_COMPONENT_LITERALS = re.compile(
    r"\b(?:\w+_type|component)\s*(?:=|!=|(?:NOT\s+)?IN)\s*(\([^()]*\)|'[^']*')", re.IGNORECASE
)
_OPTION_LITERALS = re.compile(
    r"\boption\s*(?:=|!=|(?:NOT\s+)?IN)\s*(\([^()]*\)|'[^']*')", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class RuleMeta:
    name: str
    severity: Severity
    kind: str
    message: str


@dataclass(frozen=True, slots=True)
class RuleViolation:
    rule: str
    severity: Severity
    kind: str
    values: dict[str, object]
    message: str


@dataclass(frozen=True, slots=True)
class ViewDiagnostic:
    rule: str
    violation_count: int
    populated_inputs: tuple[str, ...]
    empty_inputs: tuple[str, ...]

    @property
    def exercised(self) -> bool:
        """True when every dynamic base table read by the view has at least one row."""
        return bool(self.populated_inputs) and not self.empty_inputs


def _sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _sql_literal(value: object) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _scalar_obs_kinds(field: files.InputField) -> set[tuple[str, bool]]:
    match field:
        case files.CellID():
            return {("cellid", False)}
        case files.Integer():
            return {("integer", False)}
        case files.Double():
            return {("double", False)}
        case files.String():
            return {("boundname", field.when == "boundnames")}
        case files.Union():
            out: set[tuple[str, bool]] = set()
            for arm in field.arms.values():
                out |= _scalar_obs_kinds(arm)
            return out
        case _:
            return {("text", False)}


def _extract_obs_forms(field: files.ObservationField) -> set[tuple[str, str, bool]]:
    match field:
        case files.Union():
            out: set[tuple[str, str, bool]] = set()
            for arm in field.arms.values():
                out |= _extract_obs_forms(arm)  # type: ignore[arg-type]
            return out
        case files.Record():
            fvals = list(field.fields.values())
            if len(fvals) == 1:
                return {(k1, "none", nb1) for k1, nb1 in _scalar_obs_kinds(fvals[0])}
            if len(fvals) >= 2:
                first_kinds = _scalar_obs_kinds(fvals[0])
                second_kinds = _scalar_obs_kinds(fvals[1])
                return {(k1, k2, nb1 or nb2) for k1, nb1 in first_kinds for k2, nb2 in second_kinds}
            return set()
        case _:
            return {(k1, "none", nb1) for k1, nb1 in _scalar_obs_kinds(field)}


def load_constraints_sql(path: str | PathLike[str] | None = None) -> str:
    target = DEFAULT_CONSTRAINTS_PATH if path is None else Path(path).expanduser().resolve()
    return target.read_text(encoding="utf-8")


def build_component_catalog(
    logical: LogicalSpec,
    component_names: Iterable[str],
) -> dict[str, tuple[tuple[object, ...], ...]]:
    """Derive the static catalog rows that need only the logical spec and component names."""
    model_rows: list[tuple[object, ...]] = []
    model_dis_rows: list[tuple[object, ...]] = []
    for mtype, mspec in sorted(logical.simulation.models.items()):
        model_rows.append((mtype, mspec.solution or "", mspec.dependent_variable or ""))
        for dis_type in sorted(mspec.discretizations):
            model_dis_rows.append((mtype, dis_type))

    role_impl_rows: list[tuple[object, ...]] = []
    for rname, rspec in sorted(logical.roles.roles.items()):
        for comp_name, impl in sorted(rspec.implementations.items()):
            gate = impl.when or rspec.gate_option or ""
            source_kind = (
                "bound"
                if impl.bound is not None
                else "path"
                if impl.path is not None
                else (impl.kind or "")
            )
            bound_dim = impl.bound or ""
            role_impl_rows.append((rname, comp_name, rspec.key_kind, gate, source_kind, bound_dim))

    exchange_rows: list[tuple[object, ...]] = []
    apt_rows: list[tuple[object, ...]] = []
    known_models = set(logical.simulation.models)
    names = set(component_names)
    for cname in sorted(names):
        prefix, _, suffix = cname.partition("-")
        if prefix == "exg" and len(suffix) == 6:
            m1, m2 = f"{suffix[:3]}-nam", f"{suffix[3:]}-nam"
            if m1 in known_models and m2 in known_models:
                exchange_rows.append((cname, m1, m2))
        elif prefix in ("gwt", "gwe") and _APT_FLOW_MAP.get(suffix) in names:
            apt_rows.append((cname, _APT_FLOW_MAP[suffix]))

    return {
        "model_spec": tuple(model_rows),
        "model_dis_type": tuple(model_dis_rows),
        "exchange_spec": tuple(exchange_rows),
        "role_impl": tuple(role_impl_rows),
        "apt_component": tuple(apt_rows),
    }


def build_static_catalog(
    logical: LogicalSpec,
    file_specs: Mf6FileSpecs,
) -> dict[str, tuple[tuple[object, ...], ...]]:
    """Derive static catalog rows from logical and file-format specs."""
    obs_form_rows = [
        (cname, obstype, id_kind, id2_kind, int(needs_bn))
        for cname, comp in sorted(file_specs.components.items())
        for obstype, ofield in sorted((comp.observations or {}).items())
        for id_kind, id2_kind, needs_bn in sorted(_extract_obs_forms(ofield))
    ]
    return {
        **build_component_catalog(logical, file_specs.components),
        "obs_form": tuple(obs_form_rows),
    }


def seed_static_catalog(
    conn: sqlite3.Connection,
    catalog: dict[str, tuple[tuple[object, ...], ...]],
) -> None:
    for table in STATIC_CATALOG_TABLES:
        rows = catalog.get(table, ())
        if not rows:
            continue
        placeholders = ", ".join("?" for _ in rows[0])
        conn.executemany(
            f"INSERT INTO {_sql_ident(table)} VALUES ({placeholders})",
            rows,
        )


def export_constraints_sql(
    logical: LogicalSpec,
    file_specs: Mf6FileSpecs,
    *,
    sql: str | None = None,
) -> str:
    """Return a standalone SQLite script with DDL and static catalog inserts."""
    base_sql = load_constraints_sql() if sql is None else sql
    catalog = build_static_catalog(logical, file_specs)
    sections = [base_sql.rstrip()]
    insert_lines = ["-- Static catalog rows (generated from logical/ and formats/mf6_files/)"]
    for table in STATIC_CATALOG_TABLES:
        for row in catalog.get(table, ()):
            vals = ", ".join(_sql_literal(v) for v in row)
            insert_lines.append(f"INSERT INTO {table} VALUES ({vals});")
    sections.append("\n".join(insert_lines))
    return "\n\n".join(sections) + "\n"


def create_constraint_db(
    logical: LogicalSpec,
    file_specs: Mf6FileSpecs,
    *,
    sql: str | None = None,
    database: str = ":memory:",
) -> sqlite3.Connection:
    ddl = load_constraints_sql() if sql is None else sql
    conn = sqlite3.connect(database)
    conn.executescript(ddl)
    seed_static_catalog(conn, build_static_catalog(logical, file_specs))
    return conn


def _validate_sql_names(sql: str, file_specs: Mf6FileSpecs) -> list[ValidationIssue]:
    """Check that component and option names compared in the SQL exist in the file specs."""
    options = {
        name
        for component in file_specs.components.values()
        if (block := (component.blocks or {}).get("options")) is not None
        for name in block.get_fields(recurse=True)
    }
    code = _SQL_COMMENT.sub("", sql)
    issues: list[ValidationIssue] = []
    for kind, pattern, known in (
        ("component", _COMPONENT_LITERALS, set(file_specs.components)),
        ("option", _OPTION_LITERALS, options),
    ):
        used = {
            name for expr in pattern.findall(code) for name in _SQL_STRING.findall(expr) if name
        }
        for name in sorted(used - known):
            issues.append(
                ValidationIssue(
                    check=f"sql_{kind}",
                    subject=name,
                    message=f"constraints.sql names {kind} {name!r}, which no file spec defines",
                )
            )
    return issues


def validate_constraints(
    sql: str | None = None,
    *,
    logical: LogicalSpec | None = None,
    file_specs: Mf6FileSpecs | None = None,
) -> list[ValidationIssue]:
    ddl = load_constraints_sql() if sql is None else sql
    issues: list[ValidationIssue] = []

    conn = sqlite3.connect(":memory:")
    try:
        try:
            conn.executescript(ddl)
        except sqlite3.Error as exc:
            return [ValidationIssue(check="sql_exec", subject="constraints.sql", message=str(exc))]

        if (logical is None) != (file_specs is None):
            raise ValueError("logical and file_specs must be provided together")
        if logical is not None and file_specs is not None:
            issues.extend(_validate_sql_names(ddl, file_specs))
            try:
                seed_static_catalog(conn, build_static_catalog(logical, file_specs))
            except sqlite3.Error as exc:
                issues.append(
                    ValidationIssue(
                        check="static_catalog", subject="constraints.sql", message=str(exc)
                    )
                )

        views = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'view' ORDER BY name"
            ).fetchall()
        ]
        view_cols: dict[str, set[str]] = {}
        for view in views:
            try:
                cur = conn.execute(f"SELECT * FROM {_sql_ident(view)} LIMIT 0")
                view_cols[view] = {desc[0] for desc in (cur.description or ())}
            except sqlite3.Error as exc:
                issues.append(ValidationIssue(check="sql_view", subject=view, message=str(exc)))

        try:
            meta_rows = conn.execute(
                "SELECT name, severity, kind, message FROM rule_meta ORDER BY name"
            ).fetchall()
        except sqlite3.Error as exc:
            issues.append(ValidationIssue(check="rule_meta", subject="rule_meta", message=str(exc)))
            return issues

        meta_by_name = {
            name: RuleMeta(name=name, severity=severity, kind=kind, message=message)
            for name, severity, kind, message in meta_rows
        }
        violation_views = {v for v in views if v.startswith(("err_", "warn_"))}

        for view in sorted(violation_views - set(meta_by_name)):
            issues.append(
                ValidationIssue(
                    check="rule_meta_missing",
                    subject=view,
                    message=f"Violation view {view!r} is missing an entry in rule_meta",
                )
            )
        for name in sorted(set(meta_by_name) - set(views)):
            issues.append(
                ValidationIssue(
                    check="rule_meta_orphan",
                    subject=name,
                    message=f"rule_meta entry {name!r} does not match any view",
                )
            )

        for name, meta in sorted(meta_by_name.items()):
            expected_sev = "warning" if name.startswith("warn_") else "error"
            if meta.severity != expected_sev:
                issues.append(
                    ValidationIssue(
                        check="rule_meta_severity",
                        subject=name,
                        message=(
                            f"rule_meta severity for {name!r} is {meta.severity!r}, "
                            f"expected {expected_sev!r}"
                        ),
                    )
                )
            if not meta.message.strip():
                issues.append(
                    ValidationIssue(
                        check="rule_meta_message",
                        subject=name,
                        message=f"rule_meta message for {name!r} must be non-empty",
                    )
                )
                continue
            cols = view_cols.get(name)
            if cols is None:
                continue
            for _, field_name, _, _ in _FORMATTER.parse(meta.message):
                if field_name is not None and field_name not in cols:
                    issues.append(
                        ValidationIssue(
                            check="rule_meta_placeholder",
                            subject=name,
                            message=(
                                f"message placeholder {{{field_name}}} is not a column of view "
                                f"{name!r} ({sorted(cols)!r})"
                            ),
                        )
                    )
    finally:
        conn.close()

    return issues


def check_constraints_strict(
    sql: str | None = None,
    *,
    logical: LogicalSpec | None = None,
    file_specs: Mf6FileSpecs | None = None,
) -> None:
    issues = validate_constraints(sql, logical=logical, file_specs=file_specs)
    raise_on_issues("Constraint validation", issues)


def evaluate_constraints(conn: sqlite3.Connection) -> list[RuleViolation]:
    meta_rows = conn.execute(
        "SELECT name, severity, kind, message FROM rule_meta ORDER BY name"
    ).fetchall()
    violations: list[RuleViolation] = []
    for name, severity, kind, template in meta_rows:
        cur = conn.execute(f"SELECT * FROM {_sql_ident(name)}")
        col_names = [desc[0] for desc in (cur.description or ())]
        for row in cur.fetchall():
            values = dict(zip(col_names, row))
            violations.append(
                RuleViolation(
                    rule=name,
                    severity=severity,
                    kind=kind,
                    values=values,
                    message=template.format(**values),
                )
            )
    return violations


def diagnose_constraints(conn: sqlite3.Connection) -> list[ViewDiagnostic]:
    """Report firing counts and dynamic table coverage per violation view."""
    static_and_meta = set(STATIC_CATALOG_TABLES) | {"rule_meta"}
    all_tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    dynamic_tables = all_tables - static_and_meta
    row_counts: dict[str, int] = {
        tbl: int(conn.execute(f"SELECT COUNT(*) FROM {_sql_ident(tbl)}").fetchone()[0])
        for tbl in dynamic_tables
    }

    rule_names = [row[0] for row in conn.execute("SELECT name FROM rule_meta ORDER BY name")]
    diagnostics: list[ViewDiagnostic] = []
    for name in rule_names:
        count = int(conn.execute(f"SELECT COUNT(*) FROM {_sql_ident(name)}").fetchone()[0])
        referenced: set[str] = set()

        def _authorizer(
            action: int,
            arg1: str | None,
            arg2: str | None,
            db_name: str | None,
            source: str | None,
            _refs: set[str] = referenced,
        ) -> int:
            if action == sqlite3.SQLITE_READ and arg1 is not None and arg1 in dynamic_tables:
                _refs.add(arg1)
            return sqlite3.SQLITE_OK

        conn.set_authorizer(_authorizer)
        try:
            conn.execute(f"SELECT * FROM {_sql_ident(name)} LIMIT 0")
        finally:
            conn.set_authorizer(None)

        inputs = sorted(referenced)
        populated = tuple(t for t in inputs if row_counts.get(t, 0) > 0)
        empty = tuple(t for t in inputs if row_counts.get(t, 0) == 0)
        diagnostics.append(
            ViewDiagnostic(
                rule=name,
                violation_count=count,
                populated_inputs=populated,
                empty_inputs=empty,
            )
        )
    return diagnostics
