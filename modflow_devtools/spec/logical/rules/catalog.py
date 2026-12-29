"""EDB schema and static catalog derived from the logical and file-format specs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from modflow_devtools.spec.formats.mf6_files import schema as files
from modflow_devtools.spec.logical.rules.ast import ColType

if TYPE_CHECKING:
    from modflow_devtools.spec.formats.mf6_files.schema import Mf6FileSpecs
    from modflow_devtools.spec.logical.schema import LogicalSpec


@dataclass(frozen=True, slots=True)
class ColumnSchema:
    """Typed column definition in an EDB or IDB relational predicate."""

    name: str
    col_type: ColType
    nocase: bool = True


@dataclass(frozen=True, slots=True)
class PredicateSchema:
    """Typed schema of a relational predicate (table or derived view)."""

    name: str
    columns: tuple[ColumnSchema, ...]
    static_catalog: bool = False
    description: str = ""

    @property
    def arity(self) -> int:
        """Return the number of columns of this predicate."""
        return len(self.columns)

    @property
    def column_names(self) -> tuple[str, ...]:
        """Return column names in positional order."""
        return tuple(c.name for c in self.columns)

    @property
    def column_types(self) -> tuple[ColType, ...]:
        """Return column types in positional order."""
        return tuple(c.col_type for c in self.columns)


@dataclass(frozen=True, slots=True)
class RuleSchema:
    """Complete EDB predicate schema and static catalog rows for constraint rules."""

    predicates: dict[str, PredicateSchema]
    static_rows: dict[str, tuple[tuple[object, ...], ...]]


def _col(name: str, col_type: ColType, *, nocase: bool = True) -> ColumnSchema:
    return ColumnSchema(
        name=name, col_type=col_type, nocase=nocase if col_type == "text" else False
    )


def _pred(
    name: str,
    cols: list[tuple[str, ColType]],
    *,
    static_catalog: bool = False,
    description: str = "",
) -> PredicateSchema:
    return PredicateSchema(
        name=name,
        columns=tuple(_col(c, t) for c, t in cols),
        static_catalog=static_catalog,
        description=description,
    )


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


def build_rule_schema(
    logical: LogicalSpec,
    file_specs: Mf6FileSpecs | None = None,
) -> RuleSchema:
    """Build the EDB predicate schema and static catalog from logical and file-format specs.

    Parameters
    ----------
    logical : LogicalSpec
        Logical specification (entity graph, model metadata, roles, options, concepts).
    file_specs : Mf6FileSpecs, optional
        Input-file specification used to populate static observation forms,
        exchange endpoint types, and advanced transport pairings.

    Returns
    -------
    RuleSchema
        Typed EDB predicates and pre-populated static catalog rows.
    """
    pred_list: list[PredicateSchema] = [
        # --- Static catalog predicates (seeded from logical and file-format specs) ---
        _pred(
            "model_type_spec",
            [("model_type", "text"), ("solution_type", "text"), ("dependent_variable", "text")],
            static_catalog=True,
            description="Logical model types from simulation.toml.",
        ),
        _pred(
            "model_dis_type",
            [("model_type", "text"), ("dis_type", "text")],
            static_catalog=True,
            description="Valid discretization components for each model type.",
        ),
        _pred(
            "exchange_type_spec",
            [("exchange_type", "text"), ("model1_type", "text"), ("model2_type", "text")],
            static_catalog=True,
            description="Expected (model1, model2) types for each exchange component.",
        ),
        _pred(
            "role_impl",
            [
                ("role", "text"),
                ("component", "text"),
                ("key_kind", "text"),
                ("gate_option", "text"),
                ("source_kind", "text"),
            ],
            static_catalog=True,
            description="Cross-component role implementations from roles.toml.",
        ),
        _pred(
            "obs_form",
            [
                ("component", "text"),
                ("obstype", "text"),
                ("id_kind", "text"),
                ("id2_kind", "text"),
                ("needs_boundnames", "boolean"),
            ],
            static_catalog=True,
            description="Allowed (id_kind, id2_kind) wire forms per component observation type.",
        ),
        _pred(
            "apt_component",
            [("package_type", "text"), ("flow_type", "text")],
            static_catalog=True,
            description="Advanced transport components and their required GWF flow package type.",
        ),
        # --- Simulation graph entities & arrows (projected from logical/simulation.toml) ---
        _pred(
            "tdis_period",
            [("iper", "integer"), ("perlen", "real"), ("nstp", "integer")],
            description="Stress periods declared in sim-tdis.",
        ),
        _pred(
            "model",
            [("name", "text"), ("model_type", "text"), ("grid_type", "text")],
            description="Models declared in sim-nam (name, model_type, discretization type).",
        ),
        _pred(
            "exchange",
            [
                ("id", "text"),
                ("exchange_type", "text"),
                ("model1", "text"),
                ("model2", "text"),
            ],
            description="Exchanges declared in sim-nam with hosted model1 and model2 arrows.",
        ),
        _pred(
            "solution",
            [("id", "text"), ("solution_type", "text"), ("mxiter", "integer")],
            description="Solutions declared in sim-nam solutiongroup blocks.",
        ),
        _pred(
            "solution_model",
            [("solution", "text"), ("model", "text")],
            description="Hosted solution -> model assignments from sim-nam.",
        ),
        _pred(
            "package",
            [("owner", "text"), ("name", "text"), ("package_type", "text")],
            description="Packages owned by a model or exchange with hosted package name.",
        ),
        _pred(
            "spc",
            [
                ("id", "text"),
                ("ssm", "text"),
                ("owner_model", "text"),
                ("spc_type", "text"),
                ("flow_package", "text"),
                ("mixed", "boolean"),
                ("maxbound", "integer"),
            ],
            description="SPC/SPCA entities bound by SSM fileinput with hosted flow_package.",
        ),
        _pred(
            "pkg_option",
            [("owner", "text"), ("name", "text"), ("option", "text"), ("value", "text")],
            description="Active option settings on a component (keywords have value 'true').",
        ),
        _pred(
            "pkg_dim",
            [("owner", "text"), ("name", "text"), ("dim", "text"), ("value", "integer")],
            description="Declared integer dimension values on a component.",
        ),
        _pred(
            "pkg_aux",
            [("owner", "text"), ("name", "text"), ("auxname", "text")],
            description="Auxiliary variable names declared in a component's AUXILIARY option.",
        ),
        _pred(
            "pkg_boundname",
            [("owner", "text"), ("name", "text"), ("boundname", "text")],
            description="Boundnames defined by a component's entries.",
        ),
        _pred(
            "role_key",
            [
                ("owner", "text"),
                ("package", "text"),
                ("role", "text"),
                ("key_id", "integer"),
            ],
            description="Valid 1-based integer role keys exposed by a package.",
        ),
        # --- Cross-component data tables ---
        _pred(
            "mvr_pkg",
            [("mvr_owner", "text"), ("mvr", "text"), ("mname", "text"), ("pname", "text")],
            description="Packages registered in a gwf-mvr PACKAGES block.",
        ),
        _pred(
            "mvr_period",
            [
                ("mvr_owner", "text"),
                ("mvr", "text"),
                ("iper", "integer"),
                ("mname1", "text"),
                ("pname1", "text"),
                ("id1", "integer"),
                ("mname2", "text"),
                ("pname2", "text"),
                ("id2", "integer"),
            ],
            description="Water/mass mover entries in a gwf-mvr PERIOD block.",
        ),
        _pred(
            "ssm_source",
            [
                ("model", "text"),
                ("ssm", "text"),
                ("pname", "text"),
                ("srctype", "text"),
                ("auxname", "text"),
            ],
            description="Entries in a gwt-ssm or gwe-ssm SOURCES block.",
        ),
        _pred(
            "ssm_fileinput",
            [("model", "text"), ("ssm", "text"), ("pname", "text"), ("spc", "text")],
            description="Entries in a gwt-ssm or gwe-ssm FILEINPUT block.",
        ),
        _pred(
            "spc_entry",
            [("spc", "text"), ("iper", "integer"), ("bndno", "integer")],
            description="Boundary index entries in a utl-spc PERIOD block.",
        ),
        _pred(
            "hpc_partition",
            [("hpc", "text"), ("mname", "text")],
            description="Model partition entries in a utl-hpc PARTITIONS block.",
        ),
        _pred(
            "cxs_ref",
            [("model", "text"), ("pkg", "text"), ("idcxs", "integer")],
            description="Cross-section references (idcxs) in CHF/OLF packages.",
        ),
        _pred(
            "cxs_section",
            [("model", "text"), ("ifno", "integer")],
            description="Cross-section definitions in chf-cxs PACKAGEDATA.",
        ),
        _pred(
            "obs_entry",
            [
                ("target_owner", "text"),
                ("target", "text"),
                ("target_type", "text"),
                ("obstype", "text"),
                ("id_kind", "text"),
                ("id_text", "text"),
                ("id2_kind", "text"),
                ("id2_text", "text"),
            ],
            description="Observation entries in utl-obs CONTINUOUS blocks.",
        ),
        _pred(
            "model_grid_dim",
            [
                ("model", "text"),
                ("nlay", "integer"),
                ("nrow", "integer"),
                ("ncol", "integer"),
                ("ncpl", "integer"),
                ("nodes", "integer"),
            ],
            description="Grid dimension summary for each model discretization.",
        ),
        _pred(
            "grid_cell",
            [
                ("model", "text"),
                ("node", "integer"),
                ("top", "real"),
                ("bot", "real"),
                ("idomain", "integer"),
            ],
            description="Per-cell elevation and active-domain state.",
        ),
        _pred(
            "bnd_cell",
            [("model", "text"), ("pkg", "text"), ("iper", "integer"), ("node", "integer")],
            description="List-based boundary cell references.",
        ),
        _pred(
            "sfr_conn",
            [
                ("model", "text"),
                ("pkg", "text"),
                ("ifno", "integer"),
                ("target", "integer"),
                ("direction", "text"),
            ],
            description="Directed SFR reach connections ('upstream' or 'downstream').",
        ),
    ]

    predicates = {p.name: p for p in pred_list}

    # Populate static catalog tables from logical and file-format specs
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
            role_impl_rows.append((rname, comp_name, rspec.key_kind, gate, source_kind))

    obs_form_rows: list[tuple[object, ...]] = []
    exchange_type_rows: list[tuple[object, ...]] = []
    apt_rows: list[tuple[object, ...]] = []

    if file_specs is not None:
        known_models = set(logical.simulation.models)
        for cname, comp in sorted(file_specs.components.items()):
            if comp.observations:
                for obstype, ofield in sorted(comp.observations.items()):
                    for id_kind, id2_kind, needs_bn in sorted(_extract_obs_forms(ofield)):
                        obs_form_rows.append((cname, obstype, id_kind, id2_kind, needs_bn))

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
        # Fallback when file_specs is omitted: derive standard exchange and APT pairs from logical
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

    static_rows: dict[str, tuple[tuple[object, ...], ...]] = {
        "model_type_spec": tuple(model_type_rows),
        "model_dis_type": tuple(model_dis_rows),
        "exchange_type_spec": tuple(exchange_type_rows),
        "role_impl": tuple(role_impl_rows),
        "obs_form": tuple(obs_form_rows),
        "apt_component": tuple(apt_rows),
    }

    return RuleSchema(predicates=predicates, static_rows=static_rows)
