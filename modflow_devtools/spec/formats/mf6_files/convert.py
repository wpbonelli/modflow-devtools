"""Convert legacy ``modflow_devtools.dfns`` v2.0.0.dev3 specs into ``Mf6FileSpecs``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from modflow_devtools.spec.formats.mf6_files import schema as files

if TYPE_CHECKING:
    from modflow_devtools.dfns import schema as legacy
    from modflow_devtools.dfns.schema import Component as LegacyComponent
    from modflow_devtools.dfns.schema import Dfns as LegacyDfns
    from modflow_devtools.dfns.schema import InputField as LegacyInputField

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


def _convert_pk(pk: legacy.PrimaryKey | None) -> files.PrimaryKey | None:
    if pk is None:
        return None
    return files.PrimaryKey(scope=pk.scope)


def _convert_local_fk(fk: legacy.ForeignKey | None) -> files.ForeignKey | None:
    """Keep strictly local FKs (local ``block.field`` or ``<=dim``); drop cross-component FKs."""
    if fk is None:
        return None
    if fk.rule is not None or fk.key is not None or fk.component is not None:
        return None
    return files.ForeignKey(path=fk.path, bound=fk.bound, scope=fk.scope)


def _convert_cell_model(model: legacy.CellModel) -> files.CellModel:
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


def _common_field_kwargs(field: LegacyInputField) -> dict[str, object]:
    return {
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


def _convert_field(
    field: LegacyInputField,
    component: LegacyComponent,
    block_name: str,
) -> files.InputField:
    common = _common_field_kwargs(field)
    f: Any = field
    match field.type:
        case "keyword":
            return files.Keyword(**common, aliases=list(f.aliases))  # type: ignore[arg-type]
        case "string":
            return files.String(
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
            return files.Integer(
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
            return files.Double(
                **common,  # type: ignore[arg-type]
                tagged=f.tagged,
                time_series=f.time_series,
            )
        case "cellid":
            return files.CellID(
                **common,  # type: ignore[arg-type]
                tagged=f.tagged,
                model=_convert_cell_model(f.model),
                allow_zero=f.allow_zero,
            )
        case "file":
            return files.File(
                **common,  # type: ignore[arg-type]
                tagged=f.tagged,
                direction=f.direction,
                mode_keyword=f.mode_keyword,
                component=list(f.component) if isinstance(f.component, list) else f.component,
                component_ftype=f.component_ftype,
                hosts=_hosts_for_file(component, block_name, field.name),
            )
        case "array":
            return files.Array(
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
            return files.Record(
                **common,  # type: ignore[arg-type]
                fields={
                    k: cast(
                        "files.Scalar | files.Array | files.Record | files.Union",
                        _convert_field(v, component, block_name),
                    )
                    for k, v in f.fields.items()
                },
            )
        case "union":
            return files.Union(
                **common,  # type: ignore[arg-type]
                arms={
                    k: cast(
                        "files.Scalar | files.Array | files.Record",
                        _convert_field(v, component, block_name),
                    )
                    for k, v in f.arms.items()
                },
            )
        case "list":
            return files.List(
                **common,  # type: ignore[arg-type]
                item=cast(
                    "files.Record | files.Union",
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
) -> files.BlockHeader | None:
    if block.header is None:
        return None
    header_field = _convert_field(block.header.field, component, block.name)
    if not block.header.fill_forward:
        return files.BlockHeader(field=header_field, persistence="none", empty_clears=False)
    if block.header.update == "replace":
        return files.BlockHeader(field=header_field, persistence="replace", empty_clears=True)
    if block.header.update == "merge":
        has_array = any(f.type == "array" for f in block.fields.values())
        if has_array:
            return files.BlockHeader(
                field=header_field,
                persistence="per_array",
                empty_clears="readarraygrid" in option_names,
            )
        return files.BlockHeader(field=header_field, persistence="per_setting", empty_clears=False)
    raise ValueError(
        f"{component.name}.{block.name}: fill_forward=True with unexpected update="
        f"{block.header.update!r}"
    )


def convert_component(component: LegacyComponent) -> files.Component:
    """Convert one legacy ``modflow_devtools.dfns`` component into ``Mf6FileSpecs`` form."""
    options_block = (component.blocks or {}).get("options")
    option_names = set(options_block.fields) if options_block is not None else set()

    dims = (
        {k: files.InputDim(value=v.value, scope=v.scope) for k, v in component.dims.items()}
        if component.dims
        else None
    )
    blocks = (
        {
            bname: files.Block(
                name=block.name,
                fields={
                    fname: _convert_field(field, component, bname)
                    for fname, field in block.fields.items()
                },
                header=_convert_header(block, component, option_names),
                write_if_empty=block.write_if_empty,
            )
            for bname, block in component.blocks.items()
        }
        if component.blocks
        else None
    )
    observations = (
        {
            oname: cast(
                "files.ObservationField",
                _convert_field(ofield, component, "observations"),
            )
            for oname, ofield in component.observations.items()
        }
        if component.observations
        else None
    )

    parent = list(component.parent) if isinstance(component.parent, list) else component.parent
    common: dict[str, object] = {
        "schema_version": files.CURRENT_FILE_SPEC_VERSION,
        "name": component.name,
        "parent": parent,
        "ftype": component.ftype,
        "developmode": component.developmode,
        "dims": dims,
        "blocks": blocks,
        "observations": observations,
    }
    if component.type == "simulation":
        return files.Simulation(**common)  # type: ignore[arg-type]
    if component.type == "model":
        return files.Model(**common)  # type: ignore[arg-type]
    if component.type == "package":
        pkg: Any = component
        return files.Package(
            **common,  # type: ignore[arg-type]
            multi=pkg.multi,
            subtype=pkg.subtype,
        )
    raise TypeError(f"Unsupported legacy component type: {type(component).__name__}")


def convert_dfns(dfns: LegacyDfns) -> files.Mf6FileSpecs:
    """Convert an entire legacy ``Dfns`` corpus into a validated ``Mf6FileSpecs``."""
    return files.Mf6FileSpecs(
        components={name: convert_component(comp) for name, comp in sorted(dfns.components.items())}
    )
