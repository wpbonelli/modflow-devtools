"""MODFLOW 6 specification (logical model and format IDLs)."""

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
    check_logical_strict,
    load_logical,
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
    "SpecRegistry",
    "ValidationIssue",
    "check_logical_strict",
    "check_memory_strict",
    "convert_dfns",
    "convert_memory_dfns",
    "load_logical",
    "validate_logical",
    "validate_memory",
]
