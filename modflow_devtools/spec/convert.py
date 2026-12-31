"""Convert legacy ``modflow_devtools.dfns`` v2.0.0.dev3 specs into a unified ``Spec``."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast, get_args

import tomli

from modflow_devtools.spec import memory as mem
from modflow_devtools.spec import schema

if TYPE_CHECKING:
    from modflow_devtools.dfns import schema as legacy
    from modflow_devtools.dfns.schema import Component as LegacyComponent
    from modflow_devtools.dfns.schema import Dfns as LegacyDfns
    from modflow_devtools.dfns.schema import InputField as LegacyInputField

_LEGACY_OPTIONS_PATH = Path(__file__).parent / "_legacy_options.toml"

# Logical model-type metadata not present in legacy DFN files.
_MODEL_METADATA: dict[str, dict[str, Any]] = {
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
_VARIANTS: dict[str, schema.Variant] = {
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
_ENCODING_FLAGS: dict[tuple[str, str], list[str]] = {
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

# IDM single-row staging buffers that are not writable runtime model parameters.
_STAGING_VARS = frozenset({"cellid_pkgdata"})


@cache
def _load_legacy_options() -> dict[str, dict[str, schema.OptionLabel]]:
    """Load option labels keyed by component name, with shared ones under ``""``."""
    with _LEGACY_OPTIONS_PATH.open("rb") as f:
        raw = tomli.load(f)

    def _options(table: dict[str, dict[str, Any]]) -> dict[str, schema.OptionLabel]:
        return {name: cast("schema.OptionLabel", o["label"]) for name, o in table.items()}

    return {
        "": _options(raw.get("common", {})),
        **{cname: _options(opts) for cname, opts in raw.get("components", {}).items()},
    }


def _legacy_option(cname: str, opt_name: str) -> schema.OptionLabel | None:
    """Classify an option from its component, its variant base, then the shared table."""
    options = _load_legacy_options()
    variant = _VARIANTS.get(cname)
    for owner in (cname, variant.base if variant is not None else None, ""):
        if owner is not None and opt_name in options.get(owner, {}):
            return options[owner][opt_name]
    return None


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


def _columns_for_file(
    component: LegacyComponent, field_name: str, ftype_column: str | None
) -> dict[schema.FileColumn, str] | None:
    columns: dict[schema.FileColumn, str] = {}
    if ftype_column is not None:
        columns["ftype"] = ftype_column
    if (component.name, field_name) == ("sim-nam", "exgfile"):
        columns["model1"] = "exgmnamea"
        columns["model2"] = "exgmnameb"
    return columns or None


def _common_field_kwargs(
    field: LegacyInputField,
    option_label: schema.OptionLabel | None = None,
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
    if option_label is not None:
        kwargs["label"] = option_label
    return kwargs


def _convert_field(
    field: LegacyInputField,
    component: LegacyComponent,
    block_name: str,
    option_label: schema.OptionLabel | None = None,
) -> schema.InputField:
    common = _common_field_kwargs(field, option_label=option_label)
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
                direction_keyword=f.direction_keyword,
                component=list(f.component) if isinstance(f.component, list) else f.component,
                columns=_columns_for_file(component, field.name, f.component_ftype),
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
            item = _convert_field(f.item, component, block_name)
            common["description"] = field.description or item.description
            return schema.List(
                **common,  # type: ignore[arg-type]
                fields=item.fields if isinstance(item, schema.Record) else None,
                arms=item.arms if isinstance(item, schema.Union) else None,
                shape=list(f.shape),
            )
        case _:
            raise TypeError(f"Unsupported legacy field type: {type(field).__name__}")


def _convert_header(
    block: legacy.Block,
    component: LegacyComponent,
    option_names: set[str],
) -> dict[str, Any]:
    """Convert a block's header to the block attributes that describe it."""
    if block.header is None:
        return {}
    header = _convert_field(block.header.field, component, block.name)
    if not block.header.fill_forward:
        return {"header": header}
    if block.header.update == "replace":
        return {"header": header, "persistence": "replace"}
    if block.header.update == "merge":
        if any(f.type == "array" for f in block.fields.values()):
            return {
                "header": header,
                "persistence": "per_array",
                "clear_if_empty": "readarraygrid" in option_names,
            }
        return {"header": header, "persistence": "per_setting"}
    raise ValueError(
        f"{component.name}.{block.name}: fill_forward=True with unexpected update="
        f"{block.header.update!r}"
    )


def _convert_roles(component: LegacyComponent) -> dict[str, schema.RoleImplementation] | None:
    roles: dict[str, schema.RoleImplementation] = {}
    for rname, key_set in (component.keys or {}).items():
        if rname not in get_args(schema.RoleName):
            continue
        path = key_set.path if isinstance(key_set.path, str) else None
        roles[rname] = schema.RoleImplementation(
            path=path,
            bound=key_set.bound,
            when=key_set.when,
        )
    roles.update(_EXTRA_ROLES.get(component.name, {}))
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


def _resolve_memory_source(
    cname: str,
    vname: str,
    legacy_source: str | list[str] | None,
    blocks: dict[str, schema.Block] | None,
    all_file_fields: set[str],
) -> str | list[str] | None:
    if cname == "gwf-npf" and vname == "condsat":
        return ["k", "k22", "k33"]
    if cname == "sln-ims" and vname == "ipc":
        return [
            "linear_acceleration",
            "preconditioner_levels",
            "preconditioner_drop_tolerance",
        ]

    if legacy_source is None:
        if vname == "bound":
            return _stress_bound_columns(blocks) or None
        if vname == "nodelist":
            return _LAYER_ARRAY_INDEX_FIELD.get(cname)
        candidates: tuple[str, ...] = _APT_PERIOD_SOURCES.get(vname, ())
        if vname in ("naux", "auxname_cst"):
            candidates = ("auxiliary",)
        elif vname == "maxbound":
            candidates = ("maxbound",)
        return next((c for c in candidates if c in all_file_fields), None)

    if isinstance(legacy_source, str) and legacy_source in all_file_fields:
        return legacy_source
    return None


def _is_settable(
    cname: str,
    vname: str,
    var_type: str,
    dtype: str,
    readonly: bool,
    set_in: Any,
    source: str | list[str] | None,
    blocks: dict[str, schema.Block] | None,
) -> bool:
    if readonly or set_in is None or vname in _STAGING_VARS:
        return False

    bname: str | None = None
    top_name: str | None = None
    if isinstance(source, str):
        bname, top_name = _locate_field(blocks, source)
        if bname == "options" and top_name is not None:
            opt = _legacy_option(cname, top_name)
            if opt in ("directive", "layout"):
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
        opt = _legacy_option(cname, top_name)
        if opt in ("logical", "mixed"):
            return True
    return False


def _convert_memory(
    legacy_comp: LegacyComponent,
    blocks: dict[str, schema.Block] | None,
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
        source = _resolve_memory_source(
            legacy_comp.name,
            vname,
            mv.source,
            blocks,
            all_file_fields,
        )
        settable = _is_settable(
            legacy_comp.name,
            vname,
            mv.type,
            mv.dtype,
            mv.readonly,
            mv.set_in,
            source,
            blocks,
        )
        flags = _ENCODING_FLAGS.get((legacy_comp.name, vname))
        var_kwargs: dict[str, Any] = {
            "set_in": mv.set_in,
            "settable": settable,
            "source": source,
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


def convert_component(component: LegacyComponent) -> schema.Component:
    """Convert one legacy ``modflow_devtools.dfns`` component to the unified schema."""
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
                opt_label = _legacy_option(component.name, fname) if bname == "options" else None
                converted_fields[fname] = _convert_field(
                    field, component, bname, option_label=opt_label
                )
            blocks[bname] = schema.Block(
                name=block.name,
                fields=converted_fields,
                write_if_empty=block.write_if_empty,
                **_convert_header(block, component, option_names),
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

    roles = _convert_roles(component)
    runtime_dims, memory_vars = _convert_memory(component, blocks)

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
        meta = _MODEL_METADATA.get(component.name, {})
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
            variant=_VARIANTS.get(component.name),
        )
    raise TypeError(f"Unsupported legacy component type: {type(component).__name__}")


def convert_dfns(dfns: LegacyDfns) -> schema.Spec:
    """Convert a legacy ``modflow_devtools.dfns.Dfns`` corpus into a unified ``Spec``."""
    return schema.Spec(
        components={
            name: convert_component(comp) for name, comp in sorted(dfns.components.items())
        },
    )
