"""Relational Datalog constraints, static type-checker, and SQLite compiler."""

from modflow_devtools.spec.logical.rules.ast import (
    Atom,
    BodyLiteral,
    ColType,
    Comparison,
    CompOp,
    Const,
    InSet,
    Rule,
    RuleMeta,
    RuleProgram,
    Severity,
    Term,
    Var,
)
from modflow_devtools.spec.logical.rules.catalog import (
    ColumnSchema,
    PredicateSchema,
    RuleSchema,
    build_rule_schema,
)
from modflow_devtools.spec.logical.rules.parser import RuleParseError, load_rules, parse_rules
from modflow_devtools.spec.logical.rules.sqlite import (
    RuleViolation,
    ViewDiagnostic,
    compile_sqlite_ddl,
    component_ddl,
    create_sqlite_db,
    diagnose_views,
    evaluate_sqlite,
)
from modflow_devtools.spec.logical.rules.validate import (
    RuleAnalysis,
    analyze_rules,
    check_rules_strict,
    validate_rules,
)

__all__ = [
    "Atom",
    "BodyLiteral",
    "ColType",
    "ColumnSchema",
    "CompOp",
    "Comparison",
    "Const",
    "InSet",
    "PredicateSchema",
    "Rule",
    "RuleAnalysis",
    "RuleMeta",
    "RuleParseError",
    "RuleProgram",
    "RuleSchema",
    "RuleViolation",
    "Severity",
    "Term",
    "Var",
    "ViewDiagnostic",
    "analyze_rules",
    "build_rule_schema",
    "check_rules_strict",
    "compile_sqlite_ddl",
    "component_ddl",
    "create_sqlite_db",
    "diagnose_views",
    "evaluate_sqlite",
    "load_rules",
    "parse_rules",
    "validate_rules",
]
