"""MODFLOW 6 specification (logical model, constraints, and format IDLs)."""

import warnings

from modflow_devtools.spec._common import CURRENT_SPEC_VERSION, ValidationIssue
from modflow_devtools.spec.formats import (
    Mf6FileSpecs,
    Mf6MemorySpecs,
    check_memory_strict,
    convert_dfns,
    convert_memory_dfns,
    validate_memory,
)
from modflow_devtools.spec.logical import (
    LogicalSpec,
    RuleMeta,
    RuleViolation,
    ViewDiagnostic,
    check_constraints_strict,
    check_logical_strict,
    create_constraint_db,
    diagnose_constraints,
    evaluate_constraints,
    export_constraints_sql,
    load_constraints_sql,
    load_logical,
    validate_constraints,
    validate_logical,
)
from modflow_devtools.spec.registry import (
    LocalSpecRegistry,
    RemoteSpecRegistry,
    SpecRegistry,
)

# Experimental API warning
warnings.warn(
    "The modflow_devtools.spec API is experimental and may change or be "
    "removed in future versions without following normal deprecation procedures. "
    "Use at your own risk. To suppress this warning, use:\n"
    "  warnings.filterwarnings('ignore', "
    "message='.*modflow_devtools.spec.*experimental.*')",
    FutureWarning,
    stacklevel=2,
)

__all__ = [
    "CURRENT_SPEC_VERSION",
    "LocalSpecRegistry",
    "LogicalSpec",
    "Mf6FileSpecs",
    "Mf6MemorySpecs",
    "RemoteSpecRegistry",
    "RuleMeta",
    "RuleViolation",
    "SpecRegistry",
    "ValidationIssue",
    "ViewDiagnostic",
    "check_constraints_strict",
    "check_logical_strict",
    "check_memory_strict",
    "convert_dfns",
    "convert_memory_dfns",
    "create_constraint_db",
    "diagnose_constraints",
    "evaluate_constraints",
    "export_constraints_sql",
    "load_constraints_sql",
    "load_logical",
    "validate_constraints",
    "validate_logical",
    "validate_memory",
]
