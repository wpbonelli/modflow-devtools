"""SQLite relational constraints loader, catalog seeder, validator, and evaluator."""

from __future__ import annotations

import sqlite3
import string
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from modflow_devtools.spec.formats.mf6_files import schema as files
from modflow_devtools.spec.logical.validate import ValidationIssue

if TYPE_CHECKING:
    from modflow_devtools.spec.formats.mf6_files.schema import Mf6FileSpecs
    from modflow_devtools.spec.logical.schema import LogicalSpec

Severity = Literal["error", "warning"]

DEFAULT_CONSTRAINTS_PATH = Path(__file__).parent / "constraints.sql"

STATIC_CATALOG_TABLES: tuple[str, ...] = (
    "model_type_spec",
    "model_dis_type",
    "exchange_type_spec",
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


@dataclass(frozen=True, slots=True)
class RuleMeta:
    """Metadata attached to a violation view (`err_*` or `warn_*`) in `rule_meta`."""

    name: str
    severity: Severity
    kind: str
    message: str


@dataclass(frozen=True, slots=True)
class RuleViolation:
    """One firing of a constraint view on a populated SQLite database."""

    rule: str
    severity: Severity
    kind: str
    values: dict[str, object]
    message: str


@dataclass(frozen=True, slots=True)
class ViewDiagnostic:
    """Coverage and firing summary for one violation view on a database."""

    rule: str
    violation_count: int
    populated_inputs: tuple[str, ...]
    empty_inputs: tuple[str, ...]

    @property
    def exercised(self) -> bool:
        """Return True when every dynamic base table read by the view has at least one row."""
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
    """Extract allowed ``(kind, needs_boundnames)`` tokens for one scalar/union obs slot."""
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
    """Extract normalized ``(id_kind, id2_kind, needs_boundnames)`` forms from an obs field."""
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
    """Read the packaged SQLite constraint DDL (default: ``logical/constraints.sql``)."""
    target = DEFAULT_CONSTRAINTS_PATH if path is None else Path(path).expanduser().resolve()
    return target.read_text(encoding="utf-8")


def build_static_catalog(
    logical: LogicalSpec,
    file_specs: Mf6FileSpecs | None = None,
) -> dict[str, tuple[tuple[object, ...], ...]]:
    """Derive static catalog rows for `constraints.sql` from logical and file-format specs."""
    model_type_rows: list[tuple[object, ...]] = []
    model_dis_rows: list[tuple[object, ...]] = []
    for mtype, mspec in sorted(logical.simulation.models.items()):
        model_type_rows.append((mtype, mspec.solution or "", mspec.dependent_variable or ""))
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

    obs_form_rows: list[tuple[object, ...]] = []
    exchange_type_rows: list[tuple[object, ...]] = []
    apt_rows: list[tuple[object, ...]] = []

    if file_specs is not None:
        known_models = set(logical.simulation.models)
        for cname, comp in sorted(file_specs.components.items()):
            if comp.observations:
                for obstype, ofield in sorted(comp.observations.items()):
                    for id_kind, id2_kind, needs_bn in sorted(_extract_obs_forms(ofield)):
                        obs_form_rows.append((cname, obstype, id_kind, id2_kind, int(needs_bn)))

            if isinstance(comp, files.Package) and comp.subtype == "exchange":
                suffix = cname.removeprefix("exg-")
                if len(suffix) == 6:
                    m1 = f"{suffix[:3]}-nam"
                    m2 = f"{suffix[3:]}-nam"
                    if m1 in known_models and m2 in known_models:
                        exchange_type_rows.append((cname, m1, m2))

            if "-" in cname:
                prefix, pkg_suffix = cname.split("-", 1)
                if prefix in ("gwt", "gwe") and pkg_suffix in _APT_FLOW_MAP:
                    flow_type = _APT_FLOW_MAP[pkg_suffix]
                    if flow_type in file_specs.components:
                        apt_rows.append((cname, flow_type))
    else:
        for m1, m2 in [
            ("chf", "gwf"),
            ("gwe", "gwe"),
            ("gwf", "gwe"),
            ("gwf", "gwf"),
            ("gwf", "gwt"),
            ("gwf", "prt"),
            ("gwt", "gwt"),
            ("olf", "gwf"),
        ]:
            m1_nam, m2_nam = f"{m1}-nam", f"{m2}-nam"
            if m1_nam in logical.simulation.models and m2_nam in logical.simulation.models:
                exchange_type_rows.append((f"exg-{m1}{m2}", m1_nam, m2_nam))
        for prefix in ("gwt", "gwe"):
            for suffix, flow_type in sorted(_APT_FLOW_MAP.items()):
                if (prefix == "gwt" and suffix.endswith("t")) or (
                    prefix == "gwe" and suffix.endswith("e")
                ):
                    apt_rows.append((f"{prefix}-{suffix}", flow_type))

    return {
        "model_type_spec": tuple(model_type_rows),
        "model_dis_type": tuple(model_dis_rows),
        "exchange_type_spec": tuple(exchange_type_rows),
        "role_impl": tuple(role_impl_rows),
        "obs_form": tuple(obs_form_rows),
        "apt_component": tuple(apt_rows),
    }


def seed_static_catalog(
    conn: sqlite3.Connection,
    catalog: dict[str, tuple[tuple[object, ...], ...]],
) -> None:
    """Insert static catalog rows into an initialized constraint database."""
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
    file_specs: Mf6FileSpecs | None = None,
    *,
    sql: str | None = None,
) -> str:
    """Return a self-contained SQLite script with `constraints.sql` and static catalog inserts."""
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
    file_specs: Mf6FileSpecs | None = None,
    *,
    sql: str | None = None,
    database: str = ":memory:",
) -> sqlite3.Connection:
    """Create and initialize a SQLite database with constraint tables, views, and static catalog."""
    ddl = load_constraints_sql() if sql is None else sql
    conn = sqlite3.connect(database)
    conn.executescript(ddl)
    seed_static_catalog(conn, build_static_catalog(logical, file_specs))
    return conn


def validate_constraints(
    sql: str | None = None,
    *,
    logical: LogicalSpec | None = None,
    file_specs: Mf6FileSpecs | None = None,
) -> list[ValidationIssue]:
    """Validate SQLite constraint DDL, views, static catalog seeding, and `rule_meta`."""
    ddl = load_constraints_sql() if sql is None else sql
    issues: list[ValidationIssue] = []

    conn = sqlite3.connect(":memory:")
    try:
        try:
            conn.executescript(ddl)
        except sqlite3.Error as exc:
            return [ValidationIssue(check="sql_exec", subject="constraints.sql", message=str(exc))]

        if logical is not None:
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
    """Raise ``ValueError`` if ``validate_constraints`` reports any issues."""
    issues = validate_constraints(sql, logical=logical, file_specs=file_specs)
    if issues:
        lines = [f"- [{i.check}] {i.subject}: {i.message}" for i in issues]
        raise ValueError(
            f"Constraint validation failed ({len(issues)} issues):\n" + "\n".join(lines)
        )


def evaluate_constraints(conn: sqlite3.Connection) -> list[RuleViolation]:
    """Query every violation view registered in `rule_meta` on ``conn``."""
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
    """Report firing counts and dynamic base-table coverage for every registered violation view."""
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
