"""Convert legacy ``v2.0.0.dev3`` memory metadata into ``formats/mf6_memory/``.

Extracts ``[memory]`` and ``[runtime_dims]`` out of legacy ``Dfns`` components and
enriches each runtime variable with:

- ``logical_source`` aligned with logical entities and data fields
  (including stress ``bound`` column lists, array-stress ``nodelist``, ``naux``/
  ``auxname_cst``, APT period arrays, ``condsat``, ``ipc``, and model ``x``);
- ``file_source`` referencing concrete input-file fields when applicable;
- ``encoding_flags`` naming layout/mixed options that alter how stored runtime
  values are interpreted;
- ``settable`` distinguishing API-writable model parameters from directives,
  layout flags, structural dimensions, and IDM staging variables.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from modflow_devtools.spec.formats.mf6_files.schema import (
    Array,
    Component,
    Double,
    Integer,
    List,
    Mf6FileSpecs,
    Record,
    String,
)
from modflow_devtools.spec.formats.mf6_memory.schema import (
    CURRENT_MEMORY_SPEC_VERSION,
    MemoryArray,
    MemoryComponentSpec,
    MemoryScalar,
    MemoryVariable,
    Mf6MemorySpecs,
    RuntimeDim,
)

if TYPE_CHECKING:
    from modflow_devtools.dfns.schema import Component as LegacyComponent
    from modflow_devtools.dfns.schema import Dfns as LegacyDfns
    from modflow_devtools.spec.logical.schema import LogicalSpec

# Layout or mixed options whose active state changes the units or interpretation
# of the value stored in a runtime memory variable.
ENCODING_FLAGS: dict[tuple[str, str], list[str]] = {
    ("gwf-npf", "k22"): ["k22overk"],
    ("gwf-npf", "k33"): ["k33overk"],
    ("gwf-sto", "ss"): ["storagecoefficient"],
    ("gwf-wel", "flowred"): ["flow_reduction_length"],
    ("gwf-welg", "flowred"): ["flow_reduction_length"],
    ("gwf-csub", "cg_ske_cr"): ["compression_indices"],
    ("chf-dfw", "manningsn"): ["length_conversion", "time_conversion"],
    ("olf-dfw", "manningsn"): ["length_conversion", "time_conversion"],
    ("gwf-sfr", "rough"): ["unit_conversion", "length_conversion", "time_conversion"],
    ("gwf-lak", "outlets_rough"): ["length_conversion", "time_conversion"],
}

# Period-block fields that are addresses/metadata rather than BOUND value columns.
_BOUND_NON_VALUE_FIELDS = frozenset({"cellid", "aux", "auxiliary", "boundname", "irch", "ievt"})

# Layer-array stress packages whose active-cell layer index field supplies nodelist.
_LAYER_ARRAY_INDEX_FIELD: dict[str, str] = {
    "gwf-rcha": "irch",
    "gwf-evta": "ievt",
}

# Grid-array stress packages whose active cells come from non-NODATA grid entries.
_GRID_ARRAY_STRESS_COMPONENTS = frozenset(
    {"gwf-chdg", "gwf-drng", "gwf-ghbg", "gwf-rivg", "gwf-welg"}
)

# APT period concentration/temperature memory arrays -> period block field name.
_APT_PERIOD_SOURCES: dict[str, tuple[str, ...]] = {
    "concrain": ("rainfall",),
    "temprain": ("rainfall",),
    "concevap": ("evaporation",),
    "tempevap": ("evaporation",),
    "concroff": ("runoff",),
    "temproff": ("runoff",),
    "conciflw": ("ext-inflow", "inflow"),
    "tempiflw": ("ext-inflow", "inflow"),
    "concrate": ("rate",),
    "temprate": ("rate",),
    "concinfl": ("infiltration",),
    "tempinfl": ("infiltration",),
    "concuzet": ("uzet",),
    "tempuzet": ("uzet",),
}

# Input-file fields that are file-linking/syntax tokens rather than logical data.
_FILE_ONLY_FIELDS = frozenset({"tab6", "tab6_filename"})

# IDM single-row staging buffers that are not writable runtime model parameters.
_STAGING_VARS = frozenset({"cellid_pkgdata"})


def _contains_field(node: Any, target: str) -> bool:
    if getattr(node, "name", None) == target:
        return True
    ntype = getattr(node, "type", None)
    if ntype == "record":
        return any(_contains_field(ch, target) for ch in node.fields.values())
    if ntype == "union":
        return any(_contains_field(ch, target) for ch in node.arms.values())
    if ntype == "list":
        return _contains_field(node.item, target)
    return False


def _locate_field(comp: Component, field_name: str) -> tuple[str | None, str | None]:
    """Return ``(block_name, top_level_field_name)`` containing ``field_name``."""
    for bname, block in (comp.blocks or {}).items():
        for top_name, field in block.fields.items():
            if _contains_field(field, field_name):
                return bname, top_name
    return None, None


def _stress_bound_columns(comp: Component) -> list[str]:
    """Return ordered value-column names mapped into a stress package's ``BOUND`` array."""
    for bname, block in (comp.blocks or {}).items():
        if "period" not in bname:
            continue
        # List-based stress packages: scalar value columns inside the period list record.
        for fname, field in block.fields.items():
            if not isinstance(field, List) or fname in _BOUND_NON_VALUE_FIELDS:
                continue
            item = field.item
            if isinstance(item, Record):
                cols = [
                    n
                    for n, f in item.fields.items()
                    if n not in _BOUND_NON_VALUE_FIELDS and isinstance(f, (Double, Integer, String))
                ]
                if cols:
                    return cols
        # Layer-array and grid-array stress packages: period value Array fields.
        array_cols = [
            fname
            for fname, field in block.fields.items()
            if isinstance(field, Array) and fname not in _BOUND_NON_VALUE_FIELDS
        ]
        if array_cols:
            return array_cols
    return []


def _parent_model_dependent_var(comp: Component, logical: LogicalSpec) -> str | None:
    """Return the dependent variable name for a model or its owning model."""
    if comp.name in logical.simulation.models:
        return logical.simulation.models[comp.name].dependent_variable
    parents = [comp.parent] if isinstance(comp.parent, str) else list(comp.parent or [])
    for parent in parents:
        if parent in logical.simulation.models:
            return logical.simulation.models[parent].dependent_variable
    return None


def _resolve_sources(
    cname: str,
    vname: str,
    legacy_source: str | list[str] | None,
    file_comp: Component,
    all_file_fields: set[str],
    logical: LogicalSpec,
) -> tuple[str | list[str] | None, str | list[str] | None]:
    """Derive ``(logical_source, file_source)`` for one runtime memory variable."""
    # Explicit derived/cross-variable mappings.
    if cname == "gwf-npf" and vname == "condsat":
        return ["k", "k22", "k33"], ["k", "k22", "k33"]
    if cname == "sln-ims" and vname == "ipc":
        ipc_sources = [
            "linear_acceleration",
            "preconditioner_levels",
            "preconditioner_drop_tolerance",
        ]
        return ipc_sources, ipc_sources

    # Stress package BOUND columns (list, layer-array, and grid-array).
    if vname == "bound" and legacy_source is None:
        cols = _stress_bound_columns(file_comp)
        if cols:
            return cols, cols
        return None, None

    # Array-based stress package NODELIST maps to logical cellid.
    if vname == "nodelist" and legacy_source is None:
        if cname in _LAYER_ARRAY_INDEX_FIELD:
            return "cellid", _LAYER_ARRAY_INDEX_FIELD[cname]
        if cname in _GRID_ARRAY_STRESS_COMPONENTS:
            return "cellid", None

    # Auxiliary metadata scalars map to options.auxiliary when declared.
    if vname in ("naux", "auxname_cst") and legacy_source is None:
        if "auxiliary" in all_file_fields:
            return "auxiliary", "auxiliary"
        return None, None

    # Preallocation bound count maps to dimensions.maxbound when declared.
    if vname == "maxbound" and legacy_source is None:
        if "maxbound" in all_file_fields:
            return "maxbound", "maxbound"
        return None, None

    # APT period concentration/temperature arrays map to period block fields.
    if vname in _APT_PERIOD_SOURCES and legacy_source is None:
        for candidate in _APT_PERIOD_SOURCES[vname]:
            if candidate in all_file_fields:
                return candidate, candidate

    # Numerical model state vector (x) and APT feature state (xnewpak).
    if vname in ("x", "xnewpak") and legacy_source is None:
        dep_var = _parent_model_dependent_var(file_comp, logical)
        return dep_var, None

    # Direct legacy string source.
    if isinstance(legacy_source, str):
        file_source: str | None = legacy_source if legacy_source in all_file_fields else None
        if file_source is None:
            return None, None
        bname, top_name = _locate_field(file_comp, file_source)
        if bname == "options" and top_name is not None:
            opt_spec = logical.option_spec(file_comp.name, top_name)
            if opt_spec is not None and opt_spec.label in ("directive", "layout"):
                return None, file_source
            return file_source, file_source
        if file_source in _FILE_ONLY_FIELDS or file_source.endswith("_filename"):
            return None, file_source
        return file_source, file_source

    return None, None


def _is_settable(
    vname: str,
    var_type: str,
    dtype: str,
    readonly: bool,
    set_in: Any,
    file_source: str | list[str] | None,
    file_comp: Component,
    logical: LogicalSpec,
) -> bool:
    """Determine whether ``vname`` is a writable API model parameter."""
    if readonly or set_in is None or vname in _STAGING_VARS:
        return False

    bname: str | None = None
    top_name: str | None = None
    if isinstance(file_source, str):
        bname, top_name = _locate_field(file_comp, file_source)
        if bname == "options" and top_name is not None:
            opt_spec = logical.option_spec(file_comp.name, top_name)
            if opt_spec is not None and opt_spec.label in ("directive", "layout"):
                return False
        if bname == "dimensions":
            return False

    if var_type == "array":
        return True
    if vname == "nbound":
        return True
    if bname in ("nonlinear", "linear"):
        return True
    if bname == "options" and top_name is not None and dtype == "double":
        opt_spec = logical.option_spec(file_comp.name, top_name)
        if opt_spec is not None and opt_spec.label in ("logical", "mixed"):
            return True
    return False


def convert_memory_component(
    legacy_comp: LegacyComponent,
    file_comp: Component,
    logical: LogicalSpec,
) -> MemoryComponentSpec | None:
    """Convert one legacy component's ``[memory]`` and ``[runtime_dims]`` to a memory spec."""
    if not legacy_comp.memory and not legacy_comp.runtime_dims:
        return None

    all_file_fields = set(file_comp.get_fields(recurse=True).keys())

    runtime_dims: dict[str, RuntimeDim] | None = None
    if legacy_comp.runtime_dims:
        runtime_dims = {
            dname: RuntimeDim(set_in=dim.set_in, scope=dim.scope)
            for dname, dim in legacy_comp.runtime_dims.items()
        }

    variables: dict[str, MemoryVariable] = {}
    for vname, mv in (legacy_comp.memory or {}).items():
        logical_source, file_source = _resolve_sources(
            legacy_comp.name,
            vname,
            mv.source,
            file_comp,
            all_file_fields,
            logical,
        )
        settable = _is_settable(
            vname,
            mv.type,
            mv.dtype,
            mv.readonly,
            mv.set_in,
            file_source,
            file_comp,
            logical,
        )
        flags = ENCODING_FLAGS.get((legacy_comp.name, vname))
        common: dict[str, Any] = {
            "set_in": mv.set_in,
            "readonly": mv.readonly,
            "settable": settable,
            "logical_source": logical_source,
            "file_source": file_source,
            "encoding_flags": list(flags) if flags else None,
            "description": mv.description,
            "budget": mv.budget,
            "output": mv.output,
            "obs_type": mv.obs_type,
        }
        if mv.type == "array":
            variables[vname] = MemoryArray(dtype=mv.dtype, shape=list(mv.shape), **common)
        else:
            variables[vname] = MemoryScalar(type=mv.type, **common)

    return MemoryComponentSpec(
        schema_version=CURRENT_MEMORY_SPEC_VERSION,
        component=legacy_comp.name,
        runtime_dims=runtime_dims,
        variables=variables,
    )


def convert_memory_dfns(
    legacy_dfns: LegacyDfns,
    file_specs: Mf6FileSpecs,
    logical: LogicalSpec,
) -> Mf6MemorySpecs:
    """Convert all components with runtime memory metadata into ``Mf6MemorySpecs``."""
    components: dict[str, MemoryComponentSpec] = {}
    for name, legacy_comp in sorted(legacy_dfns.components.items()):
        file_comp = file_specs.components[name]
        converted = convert_memory_component(legacy_comp, file_comp, logical)
        if converted is not None:
            components[name] = converted
    return Mf6MemorySpecs(components=components)
