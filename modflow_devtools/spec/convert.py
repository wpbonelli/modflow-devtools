"""Convert legacy ``modflow_devtools.dfns`` v2.0.0.dev3 specs into a unified ``Spec``."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import tomli

from modflow_devtools.spec import memory as mem
from modflow_devtools.spec import schema

if TYPE_CHECKING:
    from modflow_devtools.dfns import schema as legacy
    from modflow_devtools.dfns.schema import Component as LegacyComponent
    from modflow_devtools.dfns.schema import Dfns as LegacyDfns
    from modflow_devtools.dfns.schema import InputField as LegacyInputField

_LEGACY_OPTIONS_PATH = Path(__file__).parent / "_legacy_options.toml"

# Parent-hosted logical attributes and arrows serialized on binding rows.
# Keys are (component_name, block_name, file_field_name); model name files
# (`type == "model"`) are handled uniformly via their `packages` block.
HOSTED_BINDINGS: dict[tuple[str, str, str], dict[str, str]] = {
    ("sim-nam", "models", "mfname"): {"name": "mname"},
    ("sim-nam", "exchanges", "exgfile"): {"model1": "exgmnamea", "model2": "exgmnameb"},
    ("sim-nam", "solutiongroup", "slnfname"): {"models": "slnmnames"},
    ("gwt-ssm", "fileinput", "spc6_filename"): {"flow_package": "pname", "mixed": "mixed"},
    ("gwe-ssm", "fileinput", "spc6_filename"): {"flow_package": "pname", "mixed": "mixed"},
    ("gwf-lak", "tables", "tab6_filename"): {"feature": "ifno"},
    ("gwf-sfr", "crosssections", "tab6_filename"): {"feature": "ifno"},
    ("gwf-sfr", "period", "tab6_filename"): {"feature": "ifno"},
}

# Logical model-type metadata not present in legacy DFN files.
MODEL_METADATA: dict[str, dict[str, Any]] = {
    "gwf-nam": {
        "dependent_variable": "head",
        "solution": "sln-ims",
        "discretizations": ["gwf-dis", "gwf-disv", "gwf-disu"],
    },
    "gwt-nam": {
        "dependent_variable": "concentration",
        "solution": "sln-ims",
        "discretizations": ["gwt-dis", "gwt-disv", "gwt-disu"],
    },
    "gwe-nam": {
        "dependent_variable": "temperature",
        "solution": "sln-ims",
        "discretizations": ["gwe-dis", "gwe-disv", "gwe-disu"],
    },
    "prt-nam": {
        "dependent_variable": None,
        "solution": "sln-ems",
        "discretizations": ["prt-dis", "prt-disv"],
    },
    "chf-nam": {
        "dependent_variable": "stage",
        "solution": "sln-ims",
        "discretizations": ["chf-disv1d"],
    },
    "olf-nam": {
        "dependent_variable": "stage",
        "solution": "sln-ims",
        "discretizations": ["olf-dis2d", "olf-disv1d", "olf-disv2d"],
    },
}

# Alternate input encodings sharing a base component's logical fields.
VARIANTS: dict[str, schema.Variant] = {
    "gwf-chdg": schema.Variant(base="gwf-chd", option="readarraygrid"),
    "gwf-drng": schema.Variant(base="gwf-drn", option="readarraygrid"),
    "gwf-evta": schema.Variant(base="gwf-evt", option="readasarrays"),
    "gwf-ghbg": schema.Variant(base="gwf-ghb", option="readarraygrid"),
    "gwf-rcha": schema.Variant(base="gwf-rch", option="readasarrays"),
    "gwf-rivg": schema.Variant(base="gwf-riv", option="readarraygrid"),
    "gwf-welg": schema.Variant(base="gwf-wel", option="readarraygrid"),
    "utl-spca": schema.Variant(base="utl-spc", option="readasarrays"),
}

# Extra roles not present in legacy DFN `keys` tables.
_EXTRA_ROLES: dict[str, dict[str, schema.RoleImplementation]] = {
    "gwf-evta": {"layer_array_bound": schema.RoleImplementation(kind="ncpl")},
    "gwf-rcha": {"layer_array_bound": schema.RoleImplementation(kind="ncpl")},
}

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


@cache
def _load_legacy_options() -> dict[str, dict[str, schema.Option]]:
    with _LEGACY_OPTIONS_PATH.open("rb") as f:
        raw = tomli.load(f)
    return {
        cname: {oname: schema.Option.model_validate(ospec) for oname, ospec in opts.items()}
        for cname, opts in raw.get("components", {}).items()
    }


def _resolve_legacy_option(
    cname: str,
    opt_name: str,
    common: schema.Common,
    legacy_options: dict[str, dict[str, schema.Option]],
) -> schema.Option | None:
    comp_opts = legacy_options.get(cname)
    if comp_opts is not None and opt_name in comp_opts:
        return comp_opts[opt_name]
    variant = VARIANTS.get(cname)
    if variant is not None:
        base_opts = legacy_options.get(variant.base)
        if base_opts is not None and opt_name in base_opts:
            return base_opts[opt_name]
    return common.options.get(opt_name)


def _convert_pk(pk: legacy.PrimaryKey | None) -> schema.PrimaryKey | None:
    if pk is None:
        return None
    return schema.PrimaryKey(scope=pk.scope)


def _convert_local_fk(fk: legacy.ForeignKey | None) -> schema.ForeignKey | None:
    if fk is None:
        return None
    if fk.rule is not None or fk.key is not None or fk.component is not None:
        return None
    return schema.ForeignKey(path=fk.path, bound=fk.bound, scope=fk.scope)


def _convert_cell_model(model: legacy.CellModel) -> schema.CellModel:
    if model == "1":
        return "model1"
    if model == "2":
        return "model2"
    return None


def _hosts_for_file(
    component: LegacyComponent, block_name: str, field_name: str
) -> dict[str, str] | None:
    if component.type == "model" and block_name == "packages" and field_name == "fname":
        return {"name": "pname"}
    hosts = HOSTED_BINDINGS.get((component.name, block_name, field_name))
    return dict(hosts) if hosts is not None else None


def _common_field_kwargs(
    field: LegacyInputField,
    option_meta: schema.Option | None = None,
) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "name": field.name,
        "longname": field.longname,
        "description": field.description,
        "optional": field.optional,
        "when": field.when,
        "default": field.default,
        "developmode": field.developmode,
        "netcdf": field.netcdf,
        "removed": field.removed,
        "deprecated": field.deprecated,
    }
    if option_meta is not None:
        kwargs["label"] = option_meta.label
        kwargs["affects_values"] = option_meta.affects_values
        kwargs["notes"] = option_meta.notes
    return kwargs


def _convert_field(
    field: LegacyInputField,
    component: LegacyComponent,
    block_name: str,
    option_meta: schema.Option | None = None,
) -> schema.InputField:
    common = _common_field_kwargs(field, option_meta=option_meta)
    f: Any = field
    match field.type:
        case "keyword":
            return schema.Keyword(**common, aliases=list(f.aliases))  # type: ignore[arg-type]
        case "string":
            return schema.String(
                **common,  # type: ignore[arg-type]
                tagged=f.tagged,
                valid=list(f.valid) if f.valid is not None else None,
                case_sensitive=f.case_sensitive,
                time_series=f.time_series,
                pk=_convert_pk(f.pk),
                fk=_convert_local_fk(f.fk),
                dynamic=f.dynamic,
            )
        case "integer":
            return schema.Integer(
                **common,  # type: ignore[arg-type]
                tagged=f.tagged,
                valid=list(f.valid) if f.valid is not None else None,
                time_series=f.time_series,
                index=f.index,
                pk=_convert_pk(f.pk),
                fk=_convert_local_fk(f.fk),
                allow_zero=f.allow_zero,
            )
        case "double":
            return schema.Double(
                **common,  # type: ignore[arg-type]
                tagged=f.tagged,
                time_series=f.time_series,
            )
        case "cellid":
            return schema.CellID(
                **common,  # type: ignore[arg-type]
                tagged=f.tagged,
                model=_convert_cell_model(f.model),
                allow_zero=f.allow_zero,
            )
        case "file":
            return schema.File(
                **common,  # type: ignore[arg-type]
                tagged=f.tagged,
                direction=f.direction,
                mode_keyword=f.mode_keyword,
                component=list(f.component) if isinstance(f.component, list) else f.component,
                component_ftype=f.component_ftype,
                hosts=_hosts_for_file(component, block_name, field.name),
            )
        case "array":
            return schema.Array(
                **common,  # type: ignore[arg-type]
                tagged=f.tagged,
                dtype=f.dtype,
                shape=list(f.shape),
                time_series=f.time_series,
                layered=f.layered,
                index=f.index,
                fk=_convert_local_fk(f.fk),
                model=_convert_cell_model(f.model),
                allow_zero=f.allow_zero,
            )
        case "record":
            return schema.Record(
                **common,  # type: ignore[arg-type]
                fields={
                    k: cast(
                        "schema.Scalar | schema.Array | schema.Record | schema.Union",
                        _convert_field(v, component, block_name),
                    )
                    for k, v in f.fields.items()
                },
            )
        case "union":
            return schema.Union(
                **common,  # type: ignore[arg-type]
                arms={
                    k: cast(
                        "schema.Scalar | schema.Array | schema.Record",
                        _convert_field(v, component, block_name),
                    )
                    for k, v in f.arms.items()
                },
            )
        case "list":
            return schema.List(
                **common,  # type: ignore[arg-type]
                item=cast(
                    "schema.Record | schema.Union",
                    _convert_field(f.item, component, block_name),
                ),
                shape=list(f.shape),
            )
        case _:
            raise TypeError(f"Unsupported legacy field type: {type(field).__name__}")


def _convert_header(
    block: legacy.Block,
    component: LegacyComponent,
    option_names: set[str],
) -> schema.BlockHeader | None:
    if block.header is None:
        return None
    header_field = _convert_field(block.header.field, component, block.name)
    if not block.header.fill_forward:
        return schema.BlockHeader(field=header_field, persistence="none", empty_clears=False)
    if block.header.update == "replace":
        return schema.BlockHeader(field=header_field, persistence="replace", empty_clears=True)
    if block.header.update == "merge":
        has_array = any(f.type == "array" for f in block.fields.values())
        if has_array:
            return schema.BlockHeader(
                field=header_field,
                persistence="per_array",
                empty_clears="readarraygrid" in option_names,
            )
        return schema.BlockHeader(field=header_field, persistence="per_setting", empty_clears=False)
    raise ValueError(
        f"{component.name}.{block.name}: fill_forward=True with unexpected update="
        f"{block.header.update!r}"
    )


def _convert_roles(
    component: LegacyComponent,
    common: schema.Common,
) -> dict[str, schema.RoleImplementation] | None:
    roles: dict[str, schema.RoleImplementation] = {}
    for rname, key_set in (component.keys or {}).items():
        if rname not in common.roles:
            continue
        gate = common.roles[rname].gate_option
        when = None if key_set.when == gate else key_set.when
        path = key_set.path if isinstance(key_set.path, str) else None
        roles[rname] = schema.RoleImplementation(
            path=path,
            bound=key_set.bound,
            when=when,
        )
    for rname, impl in _EXTRA_ROLES.get(component.name, {}).items():
        if rname in common.roles:
            roles[rname] = impl
    return roles or None


def _locate_field(
    blocks: dict[str, schema.Block] | None, field_name: str
) -> tuple[str | None, str | None]:
    for bname, block in (blocks or {}).items():
        for top_name, field in block.fields.items():
            if any(f.name == field_name for f in schema.iter_subfields(field)):
                return bname, top_name
    return None, None


def _stress_bound_columns(blocks: dict[str, schema.Block] | None) -> list[str]:
    for bname, block in (blocks or {}).items():
        if "period" not in bname:
            continue
        for fname, field in block.fields.items():
            if not isinstance(field, schema.List) or fname in _BOUND_NON_VALUE_FIELDS:
                continue
            item = field.item
            if isinstance(item, schema.Record):
                cols = [
                    n
                    for n, f in item.fields.items()
                    if n not in _BOUND_NON_VALUE_FIELDS
                    and isinstance(f, (schema.Double, schema.Integer, schema.String))
                ]
                if cols:
                    return cols
        array_cols = [
            fname
            for fname, field in block.fields.items()
            if isinstance(field, schema.Array) and fname not in _BOUND_NON_VALUE_FIELDS
        ]
        if array_cols:
            return array_cols
    return []


def _parent_model_dependent_var(component: LegacyComponent) -> str | None:
    if component.name in MODEL_METADATA:
        return MODEL_METADATA[component.name]["dependent_variable"]
    parents = (
        [component.parent] if isinstance(component.parent, str) else list(component.parent or [])
    )
    for parent in parents:
        if parent in MODEL_METADATA:
            return MODEL_METADATA[parent]["dependent_variable"]
    return None


def _resolve_memory_sources(
    legacy_comp: LegacyComponent,
    vname: str,
    legacy_source: str | list[str] | None,
    blocks: dict[str, schema.Block] | None,
    all_file_fields: set[str],
    common: schema.Common,
    legacy_options: dict[str, dict[str, schema.Option]],
) -> tuple[str | list[str] | None, str | list[str] | None]:
    cname = legacy_comp.name
    if cname == "gwf-npf" and vname == "condsat":
        return ["k", "k22", "k33"], ["k", "k22", "k33"]
    if cname == "sln-ims" and vname == "ipc":
        ipc_sources = [
            "linear_acceleration",
            "preconditioner_levels",
            "preconditioner_drop_tolerance",
        ]
        return ipc_sources, ipc_sources

    if vname == "bound" and legacy_source is None:
        cols = _stress_bound_columns(blocks)
        return (cols, cols) if cols else (None, None)

    if vname == "nodelist" and legacy_source is None:
        if cname in _LAYER_ARRAY_INDEX_FIELD:
            return "cellid", _LAYER_ARRAY_INDEX_FIELD[cname]
        if cname in _GRID_ARRAY_STRESS_COMPONENTS:
            return "cellid", None

    if vname in ("naux", "auxname_cst") and legacy_source is None:
        if "auxiliary" in all_file_fields:
            return "auxiliary", "auxiliary"
        return None, None

    if vname == "maxbound" and legacy_source is None:
        if "maxbound" in all_file_fields:
            return "maxbound", "maxbound"
        return None, None

    if vname in _APT_PERIOD_SOURCES and legacy_source is None:
        for candidate in _APT_PERIOD_SOURCES[vname]:
            if candidate in all_file_fields:
                return candidate, candidate

    if vname in ("x", "xnewpak") and legacy_source is None:
        dep_var = _parent_model_dependent_var(legacy_comp)
        return dep_var, None

    if isinstance(legacy_source, str):
        file_source: str | None = legacy_source if legacy_source in all_file_fields else None
        if file_source is None:
            return None, None
        bname, top_name = _locate_field(blocks, file_source)
        if bname == "options" and top_name is not None:
            opt = _resolve_legacy_option(cname, top_name, common, legacy_options)
            if opt is not None and opt.label in ("directive", "layout"):
                return None, file_source
            return file_source, file_source
        if file_source in _FILE_ONLY_FIELDS or file_source.endswith("_filename"):
            return None, file_source
        return file_source, file_source

    return None, None


def _is_settable(
    cname: str,
    vname: str,
    var_type: str,
    dtype: str,
    readonly: bool,
    set_in: Any,
    file_source: str | list[str] | None,
    blocks: dict[str, schema.Block] | None,
    common: schema.Common,
    legacy_options: dict[str, dict[str, schema.Option]],
) -> bool:
    if readonly or set_in is None or vname in _STAGING_VARS:
        return False

    bname: str | None = None
    top_name: str | None = None
    if isinstance(file_source, str):
        bname, top_name = _locate_field(blocks, file_source)
        if bname == "options" and top_name is not None:
            opt = _resolve_legacy_option(cname, top_name, common, legacy_options)
            if opt is not None and opt.label in ("directive", "layout"):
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
        opt = _resolve_legacy_option(cname, top_name, common, legacy_options)
        if opt is not None and opt.label in ("logical", "mixed"):
            return True
    return False


def _convert_memory(
    legacy_comp: LegacyComponent,
    blocks: dict[str, schema.Block] | None,
    common: schema.Common,
    legacy_options: dict[str, dict[str, schema.Option]],
) -> tuple[dict[str, mem.RuntimeDim] | None, dict[str, mem.MemoryVariable] | None]:
    runtime_dims: dict[str, mem.RuntimeDim] | None = None
    if legacy_comp.runtime_dims:
        runtime_dims = {
            dname: mem.RuntimeDim(set_in=dim.set_in, scope=dim.scope)
            for dname, dim in legacy_comp.runtime_dims.items()
        }

    if not legacy_comp.memory:
        return runtime_dims, None

    all_file_fields: set[str] = set()
    for block in (blocks or {}).values():
        all_file_fields.update(block.get_fields(recurse=True).keys())

    variables: dict[str, mem.MemoryVariable] = {}
    for vname, mv in legacy_comp.memory.items():
        logical_source, file_source = _resolve_memory_sources(
            legacy_comp,
            vname,
            mv.source,
            blocks,
            all_file_fields,
            common,
            legacy_options,
        )
        settable = _is_settable(
            legacy_comp.name,
            vname,
            mv.type,
            mv.dtype,
            mv.readonly,
            mv.set_in,
            file_source,
            blocks,
            common,
            legacy_options,
        )
        flags = ENCODING_FLAGS.get((legacy_comp.name, vname))
        var_kwargs: dict[str, Any] = {
            "set_in": mv.set_in,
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
            variables[vname] = mem.MemoryArray(dtype=mv.dtype, shape=list(mv.shape), **var_kwargs)
        else:
            variables[vname] = mem.MemoryScalar(type=mv.type, **var_kwargs)

    return runtime_dims, variables


def convert_component(
    component: LegacyComponent,
    *,
    common: schema.Common | None = None,
) -> schema.Component:
    """Convert one legacy ``modflow_devtools.dfns`` component to the unified schema."""
    common_spec = schema.load_common() if common is None else common
    legacy_options = _load_legacy_options()
    comp_opt_table = legacy_options.get(component.name, {})

    options_block = (component.blocks or {}).get("options")
    option_names = set(options_block.fields) if options_block is not None else set()

    dims = (
        {k: schema.InputDim(value=v.value, scope=v.scope) for k, v in component.dims.items()}
        if component.dims
        else None
    )

    blocks: dict[str, schema.Block] | None = None
    if component.blocks:
        blocks = {}
        for bname, block in component.blocks.items():
            converted_fields: dict[str, schema.InputField] = {}
            for fname, field in block.fields.items():
                opt_meta: schema.Option | None = None
                if bname == "options" and fname in comp_opt_table:
                    candidate = comp_opt_table[fname]
                    if common_spec.options.get(fname) != candidate:
                        opt_meta = candidate
                converted_fields[fname] = _convert_field(
                    field, component, bname, option_meta=opt_meta
                )
            blocks[bname] = schema.Block(
                name=block.name,
                fields=converted_fields,
                header=_convert_header(block, component, option_names),
                write_if_empty=block.write_if_empty,
            )

    observations = (
        {
            oname: cast(
                "schema.ObservationField",
                _convert_field(ofield, component, "observations"),
            )
            for oname, ofield in component.observations.items()
        }
        if component.observations
        else None
    )

    roles = _convert_roles(component, common_spec)
    runtime_dims, memory_vars = _convert_memory(component, blocks, common_spec, legacy_options)

    parent = list(component.parent) if isinstance(component.parent, list) else component.parent
    common_kwargs: dict[str, object] = {
        "schema_version": schema.CURRENT_SPEC_VERSION,
        "name": component.name,
        "parent": parent,
        "ftype": component.ftype,
        "developmode": component.developmode,
        "dims": dims,
        "runtime_dims": runtime_dims,
        "roles": roles,
        "blocks": blocks,
        "observations": observations,
        "memory": memory_vars,
    }
    if component.type == "simulation":
        return schema.Simulation(**common_kwargs)  # type: ignore[arg-type]
    if component.type == "model":
        meta = MODEL_METADATA.get(component.name, {})
        dep_var = getattr(component, "dependent_variable", None)
        if dep_var is None:
            dep_var = meta.get("dependent_variable")
        return schema.Model(
            **common_kwargs,  # type: ignore[arg-type]
            dependent_variable=dep_var,
            solution=meta.get("solution"),
            discretizations=list(meta.get("discretizations", [])),
        )
    if component.type == "package":
        pkg: Any = component
        return schema.Package(
            **common_kwargs,  # type: ignore[arg-type]
            multi=pkg.multi,
            subtype=pkg.subtype,
            variant=VARIANTS.get(component.name),
        )
    raise TypeError(f"Unsupported legacy component type: {type(component).__name__}")


def convert_dfns(
    dfns: LegacyDfns,
    *,
    common: schema.Common | None = None,
) -> schema.Spec:
    """Convert a legacy ``modflow_devtools.dfns.Dfns`` corpus into a unified ``Spec``."""
    common_spec = schema.load_common() if common is None else common
    return schema.Spec(
        common=common_spec,
        components={
            name: convert_component(comp, common=common_spec)
            for name, comp in sorted(dfns.components.items())
        },
    )
