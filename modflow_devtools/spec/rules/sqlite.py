"""SQLite DDL, views compiler, and evaluator for Layer 2 Datalog rules."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from modflow_devtools.spec.formats.mf6_files import schema as files
from modflow_devtools.spec.rules.ast import (
    Atom,
    ColType,
    Comparison,
    Const,
    InSet,
    Rule,
    RuleProgram,
    Severity,
    Term,
    Var,
)
from modflow_devtools.spec.rules.catalog import PredicateSchema, RuleSchema
from modflow_devtools.spec.rules.validate import RuleAnalysis, check_rules_strict

if TYPE_CHECKING:
    from modflow_devtools.spec.logical.schema import LogicalSpec


@dataclass(frozen=True, slots=True)
class RuleViolation:
    """One violation tuple produced by evaluating a Layer 2 `err_*` or `warn_*` view."""

    predicate: str
    severity: Severity
    kind: str | None
    values: dict[str, object]
    message: str


@dataclass(frozen=True, slots=True)
class ViewDiagnostic:
    """Execution coverage report for one violation view (guarding against silent joins)."""

    predicate: str
    violation_count: int
    populated_inputs: tuple[str, ...]
    empty_inputs: tuple[str, ...]

    @property
    def exercised(self) -> bool:
        """Return True if every non-static input table referenced by this view has rows."""
        return len(self.empty_inputs) == 0


def _sql_ident(name: str) -> str:
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _sql_literal(value: object) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if value is None:
        return "NULL"
    escaped = str(value).replace("'", "''")
    return f"'{escaped}'"


def _sql_col_type(col_type: ColType, *, nocase: bool = True) -> str:
    match col_type:
        case "text":
            return "TEXT COLLATE NOCASE" if nocase else "TEXT"
        case "integer":
            return "INTEGER"
        case "real":
            return "REAL"
        case "boolean":
            return "INTEGER"


def _is_text_term(term: Term, var_types: dict[str, ColType]) -> bool:
    if isinstance(term, Const):
        return term.inferred_type() == "text"
    return var_types.get(term.name) == "text"


def _eq_expr(lhs: str, rhs: str, *, text_nocase: bool) -> str:
    if text_nocase:
        return f"({lhs} = {rhs} COLLATE NOCASE)"
    return f"({lhs} = {rhs})"


def _compile_table_ddl(pred: PredicateSchema) -> str:
    col_defs: list[str] = []
    for col in pred.columns:
        sql_t = _sql_col_type(col.col_type, nocase=col.nocase)
        col_ident = _sql_ident(col.name)
        if col.col_type == "boolean":
            col_defs.append(f"  {col_ident} {sql_t} NOT NULL CHECK ({col_ident} IN (0, 1))")
        else:
            col_defs.append(f"  {col_ident} {sql_t} NOT NULL")
    body = ",\n".join(col_defs)
    return f"CREATE TABLE {_sql_ident(pred.name)} (\n{body}\n) STRICT;"


def _compile_static_inserts(schema: RuleSchema) -> list[str]:
    stmts: list[str] = []
    for pred_name, rows in schema.static_rows.items():
        if not rows:
            continue
        pred = schema.predicates[pred_name]
        cols = ", ".join(_sql_ident(c.name) for c in pred.columns)
        tname = _sql_ident(pred_name)
        for row in rows:
            vals = ", ".join(_sql_literal(v) for v in row)
            stmts.append(f"INSERT INTO {tname} ({cols}) VALUES ({vals});")
    return stmts


def _compile_clause(
    rule: Rule,
    all_schemas: dict[str, PredicateSchema],
    *,
    recursive_pred: str | None = None,
    distinct: bool = True,
) -> str:
    """Compile one Datalog rule clause into a SQLite ``SELECT`` query."""
    pos_atoms: list[Atom] = [lit for lit in rule.body if isinstance(lit, Atom) and not lit.negated]
    neg_atoms: list[Atom] = [lit for lit in rule.body if isinstance(lit, Atom) and lit.negated]
    comparisons: list[Comparison] = [lit for lit in rule.body if isinstance(lit, Comparison)]
    in_sets: list[InSet] = [lit for lit in rule.body if isinstance(lit, InSet)]

    from_parts: list[str] = []
    where_parts: list[str] = []
    var_expr: dict[str, str] = {}
    var_types: dict[str, ColType] = {}

    # 1. Positive atoms -> FROM aliases and equi-join predicates
    for idx, atom in enumerate(pos_atoms):
        alias = f"t{idx}"
        source_name = "_rec" if atom.predicate == recursive_pred else atom.predicate
        from_parts.append(f"{_sql_ident(source_name)} AS {alias}")
        pschema = all_schemas[atom.predicate]
        for arg, col in zip(atom.args, pschema.columns):
            col_ref = f"{alias}.{_sql_ident(col.name)}"
            is_text = col.col_type == "text" and col.nocase
            if isinstance(arg, Const):
                where_parts.append(_eq_expr(col_ref, _sql_literal(arg.value), text_nocase=is_text))
            elif not arg.is_wildcard:
                if arg.name not in var_expr:
                    var_expr[arg.name] = col_ref
                    var_types[arg.name] = col.col_type
                else:
                    where_parts.append(_eq_expr(var_expr[arg.name], col_ref, text_nocase=is_text))

    # 2. Bind variables introduced by equality or positive InSet literals
    def resolve_term(term: Term) -> str:
        if isinstance(term, Const):
            return _sql_literal(term.value)
        return var_expr[term.name]

    # Positive InSet binding a variable not yet bound by a positive atom
    for idx, inset in enumerate(in_sets):
        if not inset.negated and isinstance(inset.term, Var) and inset.term.name not in var_expr:
            alias = f"s{idx}"
            val_rows = ", ".join(f"({_sql_literal(v.value)})" for v in inset.values)
            from_parts.append(f"(VALUES {val_rows}) AS {alias}(val)")
            var_expr[inset.term.name] = f"{alias}.val"
            var_types[inset.term.name] = inset.values[0].inferred_type()

    # Equality binding pass (fixpoint)
    emitted_eq_indices: set[int] = set()
    changed = True
    while changed:
        changed = False
        for idx, cmp in enumerate(comparisons):
            if cmp.op != "=" or idx in emitted_eq_indices:
                continue
            l_bound = isinstance(cmp.left, Const) or cmp.left.name in var_expr
            r_bound = isinstance(cmp.right, Const) or cmp.right.name in var_expr
            if l_bound and not r_bound and isinstance(cmp.right, Var):
                var_expr[cmp.right.name] = resolve_term(cmp.left)
                var_types[cmp.right.name] = (
                    cmp.left.inferred_type()
                    if isinstance(cmp.left, Const)
                    else var_types[cmp.left.name]
                )
                emitted_eq_indices.add(idx)
                changed = True
            elif r_bound and not l_bound and isinstance(cmp.left, Var):
                var_expr[cmp.left.name] = resolve_term(cmp.right)
                var_types[cmp.left.name] = (
                    cmp.right.inferred_type()
                    if isinstance(cmp.right, Const)
                    else var_types[cmp.right.name]
                )
                emitted_eq_indices.add(idx)
                changed = True

    # 3. Remaining comparisons
    for idx, cmp in enumerate(comparisons):
        if idx in emitted_eq_indices:
            continue
        lhs = resolve_term(cmp.left)
        rhs = resolve_term(cmp.right)
        is_text = _is_text_term(cmp.left, var_types) or _is_text_term(cmp.right, var_types)
        if cmp.op in ("=", "!=") and is_text:
            where_parts.append(f"({lhs} {cmp.op} {rhs} COLLATE NOCASE)")
        else:
            where_parts.append(f"({lhs} {cmp.op} {rhs})")

    # 4. Set membership filters
    for inset in in_sets:
        lhs = resolve_term(inset.term)
        is_text = _is_text_term(inset.term, var_types)
        vals = ", ".join(_sql_literal(v.value) for v in inset.values)
        op = "NOT IN" if inset.negated else "IN"
        if is_text:
            where_parts.append(f"({lhs} COLLATE NOCASE {op} ({vals}))")
        else:
            where_parts.append(f"({lhs} {op} ({vals}))")

    # 5. Stratified negated atoms -> NOT EXISTS
    for nidx, natom in enumerate(neg_atoms):
        nalias = f"n{nidx}"
        nschema = all_schemas[natom.predicate]
        nconds: list[str] = []
        for arg, col in zip(natom.args, nschema.columns):
            ncol = f"{nalias}.{_sql_ident(col.name)}"
            is_text = col.col_type == "text" and col.nocase
            if isinstance(arg, Const):
                nconds.append(_eq_expr(ncol, _sql_literal(arg.value), text_nocase=is_text))
            elif not arg.is_wildcard:
                nconds.append(_eq_expr(ncol, var_expr[arg.name], text_nocase=is_text))
        nwhere = f" WHERE {' AND '.join(nconds)}" if nconds else ""
        where_parts.append(
            f"NOT EXISTS (SELECT 1 FROM {_sql_ident(natom.predicate)} AS {nalias}{nwhere})"
        )

    # 6. Head projection
    select_kw = "SELECT DISTINCT" if distinct else "SELECT"
    head_exprs = ", ".join(resolve_term(arg) for arg in rule.head.args)
    sql = f"{select_kw} {head_exprs}"
    if from_parts:
        sql += f" FROM {', '.join(from_parts)}"
    if where_parts:
        sql += f" WHERE {' AND '.join(where_parts)}"
    return sql


def _compile_view_ddl(
    pred: str,
    rules: tuple[Rule, ...],
    all_schemas: dict[str, PredicateSchema],
    *,
    is_recursive: bool,
) -> str:
    pschema = all_schemas[pred]
    col_list = ", ".join(_sql_ident(c.name) for c in pschema.columns)
    vname = _sql_ident(pred)

    if not is_recursive:
        use_distinct = len(rules) == 1
        selects = [_compile_clause(r, all_schemas, distinct=use_distinct) for r in rules]
        body = "\nUNION\n".join(selects)
        return f"CREATE VIEW {vname} ({col_list}) AS\n{body};"

    base_rules = [
        r
        for r in rules
        if not any(isinstance(lit, Atom) and lit.predicate == pred for lit in r.body)
    ]
    rec_rules = [
        r for r in rules if any(isinstance(lit, Atom) and lit.predicate == pred for lit in r.body)
    ]
    base_sql = "\n  UNION\n  ".join(
        _compile_clause(r, all_schemas, distinct=False) for r in base_rules
    )
    rec_sql = "\n  UNION\n  ".join(
        _compile_clause(r, all_schemas, recursive_pred=pred, distinct=False) for r in rec_rules
    )
    return (
        f"CREATE VIEW {vname} ({col_list}) AS\n"
        f"WITH RECURSIVE _rec ({col_list}) AS (\n"
        f"  {base_sql}\n"
        f"  UNION\n"
        f"  {rec_sql}\n"
        f")\n"
        f"SELECT {col_list} FROM _rec;"
    )


def compile_sqlite_ddl(
    schema: RuleSchema,
    program: RuleProgram,
    analysis: RuleAnalysis | None = None,
    *,
    include_static_inserts: bool = True,
) -> str:
    """Compile Layer 1/3a EDB schema and Layer 2 Datalog rules into SQLite DDL and views.

    Parameters
    ----------
    schema : RuleSchema
        Typed EDB predicate schema and static catalog rows.
    program : RuleProgram
        Parsed Layer 2 Datalog rules.
    analysis : RuleAnalysis, optional
        Pre-computed static analysis from :func:`check_rules_strict`. Computed if omitted.
    include_static_inserts : bool, default True
        Whether to emit ``INSERT`` statements populating the static Layer 1/3a catalog tables.

    Returns
    -------
    str
        Executable SQLite script containing ``STRICT`` tables, static catalog rows,
        and topologically ordered ``CREATE VIEW`` statements.
    """
    if analysis is None:
        analysis = check_rules_strict(program, schema)

    all_schemas: dict[str, PredicateSchema] = {
        **schema.predicates,
        **analysis.idb_schemas,
    }

    sections: list[str] = ["PRAGMA foreign_keys = ON;"]

    # 1. EDB tables
    for pred in schema.predicates.values():
        sections.append(_compile_table_ddl(pred))

    # 2. Static catalog inserts
    if include_static_inserts:
        inserts = _compile_static_inserts(schema)
        if inserts:
            sections.append("\n".join(inserts))

    # 3. Derived IDB views in topological stratum order
    for pred_name in analysis.evaluation_order:
        rules = program.rules_for(pred_name)
        sections.append(
            _compile_view_ddl(
                pred_name,
                rules,
                all_schemas,
                is_recursive=pred_name in analysis.recursive_predicates,
            )
        )

    return "\n\n".join(sections) + "\n"


def create_sqlite_db(
    schema: RuleSchema,
    program: RuleProgram,
    analysis: RuleAnalysis | None = None,
    *,
    database: str = ":memory:",
) -> sqlite3.Connection:
    """Create and initialize a SQLite database with the compiled Layer 2 schema and views."""
    ddl = compile_sqlite_ddl(schema, program, analysis=analysis, include_static_inserts=True)
    conn = sqlite3.connect(database)
    conn.executescript(ddl)
    return conn


def evaluate_sqlite(
    conn: sqlite3.Connection,
    program: RuleProgram,
    analysis: RuleAnalysis,
) -> list[RuleViolation]:
    """Query every compiled violation view (`err_*` / `warn_*`) on ``conn``."""
    violations: list[RuleViolation] = []
    for pred in program.violation_predicates():
        pschema = analysis.idb_schemas[pred]
        meta = program.meta_for(pred)
        severity: Severity = (
            meta.severity
            if meta is not None
            else ("warning" if pred.startswith("warn_") else "error")
        )
        kind = meta.kind if meta is not None else None
        template = meta.message if meta is not None else pred
        col_names = pschema.column_names

        rows = conn.execute(f"SELECT * FROM {_sql_ident(pred)}").fetchall()
        for row in rows:
            values = dict(zip(col_names, row))
            message = template.format(**values)
            violations.append(
                RuleViolation(
                    predicate=pred,
                    severity=severity,
                    kind=kind,
                    values=values,
                    message=message,
                )
            )
    return violations


def diagnose_views(
    conn: sqlite3.Connection,
    schema: RuleSchema,
    program: RuleProgram,
    analysis: RuleAnalysis,
) -> list[ViewDiagnostic]:
    """Report firing counts and input-table coverage for every violation view."""
    edb_non_static = {name for name, p in schema.predicates.items() if not p.static_catalog}
    row_counts: dict[str, int] = {
        name: int(conn.execute(f"SELECT COUNT(*) FROM {_sql_ident(name)}").fetchone()[0])
        for name in edb_non_static
    }

    # Resolve transitive non-static EDB inputs for each IDB predicate
    deps_cache: dict[str, set[str]] = {}

    def edb_deps(pred: str, visiting: set[str]) -> set[str]:
        if pred in deps_cache:
            return deps_cache[pred]
        if pred in edb_non_static:
            return {pred}
        if pred in schema.predicates or pred in visiting:
            return set()
        visiting.add(pred)
        out: set[str] = set()
        for rule in program.rules_for(pred):
            for lit in rule.body:
                if isinstance(lit, Atom) and not lit.negated:
                    out |= edb_deps(lit.predicate, visiting)
        visiting.remove(pred)
        deps_cache[pred] = out
        return out

    diagnostics: list[ViewDiagnostic] = []
    for pred in program.violation_predicates():
        count = int(conn.execute(f"SELECT COUNT(*) FROM {_sql_ident(pred)}").fetchone()[0])
        inputs = sorted(edb_deps(pred, set()))
        populated = tuple(t for t in inputs if row_counts.get(t, 0) > 0)
        empty = tuple(t for t in inputs if row_counts.get(t, 0) == 0)
        diagnostics.append(
            ViewDiagnostic(
                predicate=pred,
                violation_count=count,
                populated_inputs=populated,
                empty_inputs=empty,
            )
        )
    return diagnostics


def _field_sql_column(field: files.InputField) -> tuple[str, str, list[str]] | None:
    """Map one Layer 3a scalar/cellid field to ``(name, sql_type, check_clauses)``."""
    checks: list[str] = []
    col_ident = _sql_ident(field.name)
    match field:
        case files.Keyword():
            checks.append(f"{col_ident} IN (0, 1)")
            return (field.name, "INTEGER", checks)
        case files.Integer():
            if field.valid:
                vals = ", ".join(str(v) for v in field.valid)
                checks.append(f"{col_ident} IN ({vals})")
            return (field.name, "INTEGER", checks)
        case files.Double():
            return (field.name, "REAL", checks)
        case files.String():
            sql_t = "TEXT" if field.case_sensitive else "TEXT COLLATE NOCASE"
            if field.valid:
                vals = ", ".join(_sql_literal(v) for v in field.valid)
                if field.case_sensitive:
                    checks.append(f"{col_ident} IN ({vals})")
                else:
                    checks.append(f"{col_ident} COLLATE NOCASE IN ({vals})")
            return (field.name, sql_t, checks)
        case files.CellID():
            return (field.name, "INTEGER", checks)
        case files.File():
            return (field.name, "TEXT", checks)
        case _:
            return None


def component_ddl(
    component: files.Component,
    logical: LogicalSpec | None = None,
) -> str:
    """Generate SQLite ``STRICT`` table DDL for one Layer 3a component.

    Compiles the component's options, dimensions, and list/record data blocks into
    normalized SQLite tables with ``COLLATE NOCASE``, ``PRIMARY KEY``, local ``CHECK``
    constraints from ``valid`` enums, and ``iper`` columns for period blocks. When
    ``logical`` is supplied, ``directive`` and ``layout`` options are omitted from the
    logical options table.

    Parameters
    ----------
    component : Component
        Layer 3a input-file component definition (e.g., ``gwf-wel``, ``gwf-maw``).
    logical : LogicalSpec, optional
        Layer 1 logical specification used to filter out ``directive`` and ``layout`` options.

    Returns
    -------
    str
        Executable SQLite ``CREATE TABLE ... STRICT`` statements for ``component``.
    """
    prefix = component.name.replace("-", "_")
    blocks = component.blocks or {}
    stmts: list[str] = []

    # 1. Options table (single row per component instance)
    opt_block = blocks.get("options")
    if opt_block is not None:
        opt_cols = [
            '  "owner" TEXT COLLATE NOCASE NOT NULL',
            '  "package" TEXT COLLATE NOCASE NOT NULL',
        ]
        for fname, field in opt_block.fields.items():
            if logical is not None and fname in logical.options.options:
                label = logical.options.classify(fname, component.name).label
                if label in ("directive", "layout"):
                    continue
            mapped = _field_sql_column(field)
            if mapped is None:
                continue
            cname, sql_t, checks = mapped
            check_sql = f" CHECK ({' AND '.join(checks)})" if checks else ""
            opt_cols.append(f"  {_sql_ident(cname)} {sql_t}{check_sql}")
        opt_cols.append('  PRIMARY KEY ("owner", "package")')
        stmts.append(
            f"CREATE TABLE {_sql_ident(f'{prefix}_options')} (\n"
            + ",\n".join(opt_cols)
            + "\n) STRICT;"
        )

    # 2. Dimensions table
    dim_block = blocks.get("dimensions")
    if dim_block is not None:
        dim_cols = [
            '  "owner" TEXT COLLATE NOCASE NOT NULL',
            '  "package" TEXT COLLATE NOCASE NOT NULL',
        ]
        for field in dim_block.fields.values():
            mapped = _field_sql_column(field)
            if mapped is None:
                continue
            cname, sql_t, checks = mapped
            nullability = "" if field.optional else " NOT NULL"
            check_sql = f" CHECK ({' AND '.join(checks)})" if checks else ""
            dim_cols.append(f"  {_sql_ident(cname)} {sql_t}{nullability}{check_sql}")
        dim_cols.append('  PRIMARY KEY ("owner", "package")')
        stmts.append(
            f"CREATE TABLE {_sql_ident(f'{prefix}_dimensions')} (\n"
            + ",\n".join(dim_cols)
            + "\n) STRICT;"
        )

    # 3. Data blocks containing List(Record) or List(Union)
    for bname, block in blocks.items():
        if bname in ("options", "dimensions"):
            continue
        is_period = block.header is not None and block.header.persistence != "none"
        for field in block.fields.values():
            if not isinstance(field, files.List):
                continue
            item = field.item
            if isinstance(item, files.Record):
                cols = [
                    '  "owner" TEXT COLLATE NOCASE NOT NULL',
                    '  "package" TEXT COLLATE NOCASE NOT NULL',
                ]
                pk_cols = ["owner", "package"]
                if is_period:
                    cols.append('  "iper" INTEGER NOT NULL')
                    pk_cols.append("iper")
                declared_pks: list[str] = []
                for rf in item.fields.values():
                    mapped = _field_sql_column(rf)
                    if mapped is None:
                        continue
                    cname, sql_t, checks = mapped
                    nullability = "" if rf.optional or rf.when else " NOT NULL"
                    check_sql = f" CHECK ({' AND '.join(checks)})" if checks else ""
                    cols.append(f"  {_sql_ident(cname)} {sql_t}{nullability}{check_sql}")
                    if getattr(rf, "pk", None) is not None:
                        pk_obj = getattr(rf, "pk")
                        if pk_obj.scope is not None and pk_obj.scope not in declared_pks:
                            declared_pks.append(pk_obj.scope)
                        if cname not in declared_pks:
                            declared_pks.append(cname)
                if declared_pks:
                    pk_list = ", ".join(_sql_ident(c) for c in [*pk_cols, *declared_pks])
                    cols.append(f"  PRIMARY KEY ({pk_list})")
                tname = (
                    f"{prefix}_{bname}" if bname == field.name else f"{prefix}_{bname}_{field.name}"
                )
                stmts.append(
                    f"CREATE TABLE {_sql_ident(tname)} (\n" + ",\n".join(cols) + "\n) STRICT;"
                )
            elif isinstance(item, files.Union):
                cols = [
                    '  "owner" TEXT COLLATE NOCASE NOT NULL',
                    '  "package" TEXT COLLATE NOCASE NOT NULL',
                ]
                if is_period:
                    cols.append('  "iper" INTEGER NOT NULL')
                arm_names = ", ".join(_sql_literal(a) for a in sorted(item.arms))
                cols.append(
                    '  "arm" TEXT COLLATE NOCASE NOT NULL '
                    f'CHECK ("arm" COLLATE NOCASE IN ({arm_names}))'
                )
                seen_cols: set[str] = {"owner", "package", "iper", "arm"}
                for arm in item.arms.values():
                    arm_fields = (
                        list(arm.fields.values()) if isinstance(arm, files.Record) else [arm]
                    )
                    for af in arm_fields:
                        if af.name in seen_cols:
                            continue
                        mapped = _field_sql_column(af)
                        if mapped is None:
                            continue
                        cname, sql_t, checks = mapped
                        check_sql = f" CHECK ({' AND '.join(checks)})" if checks else ""
                        cols.append(f"  {_sql_ident(cname)} {sql_t}{check_sql}")
                        seen_cols.add(cname)
                tname = (
                    f"{prefix}_{bname}" if bname == field.name else f"{prefix}_{bname}_{field.name}"
                )
                stmts.append(
                    f"CREATE TABLE {_sql_ident(tname)} (\n" + ",\n".join(cols) + "\n) STRICT;"
                )

    return "\n\n".join(stmts) + ("\n" if stmts else "")
