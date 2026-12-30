"""Pydantic models for the logical schema of the MODFLOW 6 specification."""

from __future__ import annotations

import re
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import tomli
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from modflow_devtools.dfns.schema import Component as LegacyComponent
    from modflow_devtools.dfns.schema import Dfns
    from modflow_devtools.spec.formats.mf6_files.schema import Component as FileComponent
    from modflow_devtools.spec.formats.mf6_files.schema import Mf6FileSpecs

    AnyComponent = LegacyComponent | FileComponent
    AnyFileSpecs = Dfns | Mf6FileSpecs

CURRENT_LOGICAL_VERSION = "0.1.0"

_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
_SET_ARROW_RE = re.compile(r"^set<([A-Za-z_]\w*)>$")
_DEFAULT_DATA_DIR = Path(__file__).parent

OptionLabel = Literal["logical", "layout", "directive", "mixed"]
OptionAttribute = Literal["schema", "binding"]
DerivationStage = Literal["none", "constant", "edit", "run"]
RoleKeyKind = Literal["index", "pk", "ncpl_align"]


def _as_list(value: Any) -> Any:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return value


def _load_entity_key(value: Any) -> Any:
    if isinstance(value, str):
        return {"column": value}
    return value


def _load_role_impl(value: Any) -> Any:
    if isinstance(value, str):
        if value.startswith("<="):
            return {"bound": value[2:]}
        if value == "ncpl":
            return {"kind": value}
        return {"path": value}
    return value


class EntityKey(BaseModel):
    """Primary key specification for a logical entity."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    column: str
    scope: str | None = None


EntityKeyT = Annotated[EntityKey | None, BeforeValidator(_load_entity_key)]


class EntitySpec(BaseModel):
    """Node in the simulation logical graph (entity set and its outgoing arrows)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    singleton: bool = False
    owner: Annotated[list[str], BeforeValidator(_as_list)] = Field(default_factory=list)
    key: EntityKeyT = None
    arrows: dict[str, str] = Field(default_factory=dict)
    attrs: dict[str, str] = Field(default_factory=dict)
    description: str | None = None

    def hosted_fields(self) -> set[str]:
        """Return logical attribute and arrow names that a parent binding row may host."""
        names = set(self.arrows) | set(self.attrs)
        if self.key is not None:
            names.add(self.key.column)
        return names


class ModelTypeSpec(BaseModel):
    """Logical metadata for a MODFLOW 6 model type."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dependent_variable: str | None = None
    solution: Literal["sln-ims", "sln-ems"] | None = None
    discretizations: list[str] = Field(default_factory=list)


class VariantSpec(BaseModel):
    """Maps an alternate input-encoding component to its canonical base component."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base: str
    option: str


class SimulationGraph(BaseModel):
    """Top-level logical entity graph, model metadata, and variants (`simulation.toml`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = CURRENT_LOGICAL_VERSION
    entities: dict[str, EntitySpec]
    models: dict[str, ModelTypeSpec] = Field(default_factory=dict)
    variants: dict[str, VariantSpec] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_graph(self) -> SimulationGraph:
        known = set(self.entities) | {"discretization"}
        for ename, entity in self.entities.items():
            for owner in entity.owner:
                if owner not in self.entities:
                    raise ValueError(f"Entity {ename!r}: owner {owner!r} is not a declared entity")
            for arrow_name, target in entity.arrows.items():
                if m := _SET_ARROW_RE.match(target):
                    base_target = m.group(1)
                else:
                    base_target = target
                if base_target not in known:
                    raise ValueError(
                        f"Entity {ename!r}: arrow {arrow_name!r} targets unknown entity {target!r}"
                    )
        for vname, vspec in self.variants.items():
            if vspec.base == vname:
                raise ValueError(f"Variant {vname!r} cannot reference itself as base")
            if vspec.base in self.variants:
                raise ValueError(
                    f"Variant {vname!r}: base {vspec.base!r} cannot itself be a variant"
                )
        return self


class RoleImpl(BaseModel):
    """How one concrete component implements a logical role."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str | None = None
    bound: str | None = None
    kind: Literal["ncpl"] | None = None
    when: str | None = None

    @model_validator(mode="after")
    def _validate_exactly_one_source(self) -> RoleImpl:
        sources = [self.path is not None, self.bound is not None, self.kind is not None]
        if sum(sources) != 1:
            raise ValueError("RoleImpl requires exactly one of 'path', 'bound', or 'kind'")
        if self.path is not None:
            parts = self.path.split(".")
            if len(parts) != 2 or not all(_IDENT_RE.match(p) for p in parts):
                raise ValueError(f"RoleImpl path {self.path!r} must have form 'block.field'")
        if self.bound is not None and not _IDENT_RE.match(self.bound):
            raise ValueError(f"RoleImpl bound {self.bound!r} must be a dimension identifier")
        if self.when is not None and not _IDENT_RE.match(self.when):
            raise ValueError(f"RoleImpl when {self.when!r} must be an option identifier")
        return self


RoleImplT = Annotated[RoleImpl, BeforeValidator(_load_role_impl)]


class RoleSpec(BaseModel):
    """Cross-component role interface and its per-component implementations."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key_kind: RoleKeyKind
    gate_option: str | None = None
    description: str | None = None
    implementations: dict[str, RoleImplT] = Field(default_factory=dict)


class RoleCatalog(BaseModel):
    """Catalog of cross-component roles (`roles.toml`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = CURRENT_LOGICAL_VERSION
    roles: dict[str, RoleSpec]

    def roles_for(self, component_name: str) -> dict[str, RoleImpl]:
        """Return all roles implemented by ``component_name``."""
        return {
            rname: rspec.implementations[component_name]
            for rname, rspec in self.roles.items()
            if component_name in rspec.implementations
        }


class OptionSpec(BaseModel):
    """Classification of one distinct MODFLOW 6 option name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: OptionLabel
    attributes: tuple[OptionAttribute, ...] = ()
    stage: DerivationStage = "none"
    notes: str | None = None

    @model_validator(mode="after")
    def _validate_stage_and_attrs(self) -> OptionSpec:
        if self.label == "layout" and self.stage == "run":
            raise ValueError("Layout options cannot have 'run' derivation stage")
        if len(set(self.attributes)) != len(self.attributes):
            raise ValueError(f"Option attributes {self.attributes!r} contain duplicates")
        return self


class OptionCatalog(BaseModel):
    """Classification of MODFLOW 6 option fields (`options.toml`).

    Cross-cutting options shared across many components live in ``common``.
    Component-owned options and per-component overrides live in ``components``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = CURRENT_LOGICAL_VERSION
    common: dict[str, OptionSpec] = Field(default_factory=dict)
    components: dict[str, dict[str, OptionSpec]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_no_redundant_overrides(self) -> OptionCatalog:
        for cname, opts in self.components.items():
            for opt_name, spec in opts.items():
                if opt_name in self.common and self.common[opt_name] == spec:
                    raise ValueError(
                        f"Component {cname!r} option {opt_name!r} duplicates common entry; "
                        "omit it unless overriding"
                    )
        return self

    def get(
        self,
        option_name: str,
        component: str | None = None,
        *,
        base: str | None = None,
    ) -> OptionSpec | None:
        """Return the classification for ``option_name`` on ``component``, or ``None``."""
        if component is not None:
            comp_opts = self.components.get(component)
            if comp_opts is not None and option_name in comp_opts:
                return comp_opts[option_name]
        if base is not None:
            base_opts = self.components.get(base)
            if base_opts is not None and option_name in base_opts:
                return base_opts[option_name]
        return self.common.get(option_name)

    def classify(
        self,
        option_name: str,
        component: str | None = None,
        *,
        base: str | None = None,
    ) -> OptionSpec:
        """Return the classification for ``option_name`` on ``component``."""
        spec = self.get(option_name, component, base=base)
        if spec is None:
            ctx = f" on component {component!r}" if component is not None else ""
            raise KeyError(f"Option {option_name!r}{ctx} is not classified in logical/options.toml")
        return spec


class LogicalComponent(BaseModel):
    """Resolved logical description of one MODFLOW 6 component."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    entity: str
    variant_of: str | None = None
    logical_options: list[str] = Field(default_factory=list)
    layout_options: list[str] = Field(default_factory=list)
    directive_options: list[str] = Field(default_factory=list)
    mixed_options: list[str] = Field(default_factory=list)
    schema_options: list[str] = Field(default_factory=list)
    binding_options: list[str] = Field(default_factory=list)
    roles: dict[str, RoleImpl] = Field(default_factory=dict)
    data_blocks: list[str] = Field(default_factory=list)


def infer_entity(component: AnyComponent) -> str:
    """Infer the logical entity name for a file-IDL component."""
    if component.type == "simulation":
        return "simulation"
    if component.type == "model":
        return "model"
    if component.name == "sim-tdis":
        return "tdis"
    if component.name in ("utl-spc", "utl-spca"):
        return "spc"
    if component.name in ("utl-laktab", "utl-sfrtab"):
        return "table"
    subtype = getattr(component, "subtype", None)
    if subtype == "exchange":
        return "exchange"
    if subtype == "solution":
        return "solution"
    if subtype == "utility":
        return "utility"
    return "package"


class LogicalSpec(BaseModel):
    """Complete logical specification (graph, roles, and options)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    simulation: SimulationGraph
    roles: RoleCatalog
    options: OptionCatalog

    @model_validator(mode="after")
    def _validate_internal_consistency(self) -> LogicalSpec:
        for vname, vspec in self.simulation.variants.items():
            opt_spec = self.option_spec(vname, vspec.option)
            if opt_spec is None:
                raise ValueError(
                    f"Variant {vname!r}: option {vspec.option!r} is not in options.toml"
                )
            if opt_spec.label not in ("layout", "mixed"):
                raise ValueError(
                    f"Variant {vname!r}: option {vspec.option!r} has label "
                    f"{opt_spec.label!r}, expected 'layout' or 'mixed'"
                )
        for rname, rspec in self.roles.roles.items():
            if rspec.gate_option is not None:
                if rspec.implementations:
                    for comp_name in rspec.implementations:
                        if self.option_spec(comp_name, rspec.gate_option) is None:
                            raise ValueError(
                                f"Role {rname!r} on {comp_name!r}: gate_option "
                                f"{rspec.gate_option!r} is not in options.toml"
                            )
                elif self.options.get(rspec.gate_option) is None:
                    raise ValueError(
                        f"Role {rname!r}: gate_option {rspec.gate_option!r} is not in options.toml"
                    )
            for comp_name, impl in rspec.implementations.items():
                if impl.when is not None and self.option_spec(comp_name, impl.when) is None:
                    raise ValueError(
                        f"Role {rname!r} on {comp_name!r}: when {impl.when!r} is not in "
                        "options.toml"
                    )
        return self

    def option_spec(self, component_name: str, option_name: str) -> OptionSpec | None:
        """Return the option classification for ``option_name`` on ``component_name``."""
        return self.options.get(
            option_name,
            component_name,
            base=self.base_component(component_name),
        )

    def classify_option(self, component_name: str, option_name: str) -> OptionSpec:
        """Return the option classification for ``option_name`` on ``component_name``."""
        return self.options.classify(
            option_name,
            component_name,
            base=self.base_component(component_name),
        )

    def base_component(self, component_name: str) -> str | None:
        """Return the base component for an alternate-encoding variant, or None."""
        vspec = self.simulation.variants.get(component_name)
        return vspec.base if vspec is not None else None

    def variant_family(self, component_name: str) -> set[str]:
        """Return ``component_name`` together with its base and sibling variant components."""
        base = self.base_component(component_name) or component_name
        family = {base}
        for vname, vspec in self.simulation.variants.items():
            if vspec.base == base:
                family.add(vname)
        return family

    def resolve_component(self, component: AnyComponent) -> LogicalComponent:
        """Resolve one file-IDL component into its logical description."""
        entity = infer_entity(component)
        variant_of = self.base_component(component.name)

        logical_opts: list[str] = []
        layout_opts: list[str] = []
        directive_opts: list[str] = []
        mixed_opts: list[str] = []
        schema_opts: list[str] = []
        binding_opts: list[str] = []

        blocks = component.blocks or {}
        options_block = blocks.get("options")
        if options_block is not None:
            for opt_name in options_block.fields:
                spec = self.classify_option(component.name, opt_name)
                match spec.label:
                    case "logical":
                        logical_opts.append(opt_name)
                    case "layout":
                        layout_opts.append(opt_name)
                    case "directive":
                        directive_opts.append(opt_name)
                    case "mixed":
                        mixed_opts.append(opt_name)
                if "schema" in spec.attributes:
                    schema_opts.append(opt_name)
                if "binding" in spec.attributes:
                    binding_opts.append(opt_name)

        data_blocks = [bname for bname in blocks if bname != "options"]
        return LogicalComponent(
            name=component.name,
            entity=entity,
            variant_of=variant_of,
            logical_options=logical_opts,
            layout_options=layout_opts,
            directive_options=directive_opts,
            mixed_options=mixed_opts,
            schema_options=schema_opts,
            binding_options=binding_opts,
            roles=self.roles.roles_for(component.name),
            data_blocks=data_blocks,
        )

    def resolve(self, dfns: AnyFileSpecs) -> dict[str, LogicalComponent]:
        """Resolve every component in ``dfns`` to its logical description."""
        return {
            name: self.resolve_component(comp) for name, comp in sorted(dfns.components.items())
        }

    @classmethod
    def load(cls, path: str | PathLike[str] | None = None) -> LogicalSpec:
        """Load the logical specification from ``path`` (default: packaged TOML files)."""
        root = _DEFAULT_DATA_DIR if path is None else Path(path).expanduser().resolve()
        with (root / "simulation.toml").open("rb") as f:
            simulation = SimulationGraph.model_validate(tomli.load(f))
        with (root / "roles.toml").open("rb") as f:
            roles = RoleCatalog.model_validate(tomli.load(f))
        with (root / "options.toml").open("rb") as f:
            options = OptionCatalog.model_validate(tomli.load(f))

        return cls(simulation=simulation, roles=roles, options=options)


def load_logical(path: str | PathLike[str] | None = None) -> LogicalSpec:
    """Load the logical specification from ``path`` (default: packaged TOML files)."""
    return LogicalSpec.load(path)
