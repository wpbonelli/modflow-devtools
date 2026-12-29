"""Pydantic models for Layer 1 (logical schema) of the MODFLOW 6 specification."""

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

CURRENT_LOGICAL_VERSION = "2.0.0.dev0"

_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
_SET_ARROW_RE = re.compile(r"^set<([A-Za-z_]\w*)>$")
_DEFAULT_DATA_DIR = Path(__file__).parent

OptionLabel = Literal["logical", "layout", "directive", "mixed"]
OptionAttribute = Literal["schema", "binding"]
DerivationStage = Literal["none", "constant", "edit", "run"]
RoleKeyKind = Literal["index", "pk", "ncpl_align", "obs_dispatch"]
LensKind = Literal["syntactic", "cross_component", "computed", "partial"]
PeriodRepresentation = Literal["snapshot", "per_array", "delta", "sparse_table"]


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
        if value in ("ncpl", "observations"):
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


class SimulationGraph(BaseModel):
    """Top-level logical entity graph and model type metadata (`simulation.toml`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = CURRENT_LOGICAL_VERSION
    entities: dict[str, EntitySpec]
    models: dict[str, ModelTypeSpec] = Field(default_factory=dict)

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
        return self


class RoleImpl(BaseModel):
    """How one concrete component implements a logical role."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str | None = None
    bound: str | None = None
    kind: Literal["ncpl", "observations"] | None = None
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


class OptionOverride(BaseModel):
    """Per-component override for an option entry in `options.toml`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: OptionLabel | None = None
    attributes: tuple[OptionAttribute, ...] | None = None
    stage: DerivationStage | None = None
    notes: str | None = None


class OptionSpec(BaseModel):
    """Classification of one distinct MODFLOW 6 option name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: OptionLabel
    attributes: tuple[OptionAttribute, ...] = ()
    stage: DerivationStage = "none"
    notes: str | None = None
    overrides: dict[str, OptionOverride] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_stage_and_attrs(self) -> OptionSpec:
        if self.label == "layout" and self.stage == "run":
            raise ValueError("Layout options cannot have 'run' derivation stage")
        if len(set(self.attributes)) != len(self.attributes):
            raise ValueError(f"Option attributes {self.attributes!r} contain duplicates")
        return self

    def for_component(self, component_name: str | None) -> OptionSpec:
        """Return the effective option classification for ``component_name``."""
        if component_name is None or component_name not in self.overrides:
            return self
        ov = self.overrides[component_name]
        return OptionSpec(
            label=ov.label if ov.label is not None else self.label,
            attributes=ov.attributes if ov.attributes is not None else self.attributes,
            stage=ov.stage if ov.stage is not None else self.stage,
            notes=ov.notes if ov.notes is not None else self.notes,
        )


class OptionCatalog(BaseModel):
    """Canonical classification of all distinct MODFLOW 6 option names (`options.toml`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = CURRENT_LOGICAL_VERSION
    options: dict[str, OptionSpec]

    def classify(self, option_name: str, component_name: str | None = None) -> OptionSpec:
        """Return the classification for ``option_name`` (applying component overrides)."""
        if option_name not in self.options:
            raise KeyError(f"Option {option_name!r} is not classified in logical/options.toml")
        return self.options[option_name].for_component(component_name)


class DerivedAttr(BaseModel):
    """A derived (generated) logical attribute declared by an option."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    stage: Literal["constant", "edit", "run"]
    option: str
    depends_on: list[str] = Field(default_factory=list)
    description: str | None = None


class LayoutOptionLens(BaseModel):
    """Describes how a layout or mixed option transforms data within a concept."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    option: str
    lens_kind: LensKind
    stage: DerivationStage = "none"
    spans_components: list[str] = Field(default_factory=list)
    partial_conditions: list[str] = Field(default_factory=list)
    description: str | None = None


class VariantLens(BaseModel):
    """Maps one concrete input-file component onto a logical concept."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    component: str
    discriminator: str | None = None
    lens_kind: LensKind = "syntactic"
    partial_conditions: list[str] = Field(default_factory=list)
    notes: str | None = None


class ConceptSpec(BaseModel):
    """Explicit logical concept override where logical structure differs from file layout."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = CURRENT_LOGICAL_VERSION
    name: str
    entity: str
    description: str | None = None
    period_representation: PeriodRepresentation | None = None
    variants: list[VariantLens]
    derived_attrs: list[DerivedAttr] = Field(default_factory=list)
    layout_lenses: list[LayoutOptionLens] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_variants(self) -> ConceptSpec:
        if not self.variants:
            raise ValueError(f"Concept {self.name!r} must declare at least one variant")
        names = [v.component for v in self.variants]
        if len(set(names)) != len(names):
            raise ValueError(f"Concept {self.name!r} repeats a variant component in {names!r}")
        return self


class LogicalComponent(BaseModel):
    """Resolved logical description of one MODFLOW 6 component."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    entity: str
    concept: str | None = None
    logical_options: list[str] = Field(default_factory=list)
    layout_options: list[str] = Field(default_factory=list)
    directive_options: list[str] = Field(default_factory=list)
    mixed_options: list[str] = Field(default_factory=list)
    schema_options: list[str] = Field(default_factory=list)
    binding_options: list[str] = Field(default_factory=list)
    roles: dict[str, RoleImpl] = Field(default_factory=dict)
    data_blocks: list[str] = Field(default_factory=list)


def infer_entity(component: AnyComponent) -> str:
    """Infer the Layer 1 entity name for a file-IDL component when not overridden."""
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
    """Complete Layer 1 logical specification (graph, roles, options, and concept overrides)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    simulation: SimulationGraph
    roles: RoleCatalog
    options: OptionCatalog
    concepts: dict[str, ConceptSpec] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_internal_consistency(self) -> LogicalSpec:
        seen_components: dict[str, str] = {}
        for cname, concept in self.concepts.items():
            if concept.entity not in self.simulation.entities:
                raise ValueError(
                    f"Concept {cname!r}: entity {concept.entity!r} is not declared in "
                    "simulation.toml"
                )
            for variant in concept.variants:
                if variant.component in seen_components:
                    other = seen_components[variant.component]
                    raise ValueError(
                        f"Component {variant.component!r} is claimed by both concepts "
                        f"{other!r} and {cname!r}"
                    )
                seen_components[variant.component] = cname
            for lens in concept.layout_lenses:
                if lens.option not in self.options.options:
                    raise ValueError(
                        f"Concept {cname!r}: layout lens option {lens.option!r} is not in "
                        "options.toml"
                    )
                opt_spec = self.options.options[lens.option]
                if opt_spec.label not in ("layout", "mixed"):
                    raise ValueError(
                        f"Concept {cname!r}: layout lens option {lens.option!r} has label "
                        f"{opt_spec.label!r}, expected 'layout' or 'mixed'"
                    )
            for derived in concept.derived_attrs:
                if derived.option not in self.options.options:
                    raise ValueError(
                        f"Concept {cname!r}: derived attr option {derived.option!r} is not in "
                        "options.toml"
                    )
        for rname, rspec in self.roles.roles.items():
            if rspec.gate_option is not None and rspec.gate_option not in self.options.options:
                raise ValueError(
                    f"Role {rname!r}: gate_option {rspec.gate_option!r} is not in options.toml"
                )
            for comp_name, impl in rspec.implementations.items():
                if impl.when is not None and impl.when not in self.options.options:
                    raise ValueError(
                        f"Role {rname!r} on {comp_name!r}: when {impl.when!r} is not in "
                        "options.toml"
                    )
        return self

    def concept_for(self, component_name: str) -> ConceptSpec | None:
        """Return the concept override owning ``component_name``, or None if 1:1 projected."""
        for concept in self.concepts.values():
            if any(v.component == component_name for v in concept.variants):
                return concept
        return None

    def resolve_component(self, component: AnyComponent) -> LogicalComponent:
        """Resolve one file-IDL component into its Layer 1 logical description."""
        concept = self.concept_for(component.name)
        entity = concept.entity if concept is not None else infer_entity(component)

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
                spec = self.options.classify(opt_name, component.name)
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
            concept=concept.name if concept is not None else None,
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
        """Resolve every component in ``dfns`` to its Layer 1 logical description."""
        return {
            name: self.resolve_component(comp) for name, comp in sorted(dfns.components.items())
        }

    @classmethod
    def load(cls, path: str | PathLike[str] | None = None) -> LogicalSpec:
        """Load the Layer 1 logical specification from ``path`` (default: packaged TOML files)."""
        root = _DEFAULT_DATA_DIR if path is None else Path(path).expanduser().resolve()
        with (root / "simulation.toml").open("rb") as f:
            simulation = SimulationGraph.model_validate(tomli.load(f))
        with (root / "roles.toml").open("rb") as f:
            roles = RoleCatalog.model_validate(tomli.load(f))
        with (root / "options.toml").open("rb") as f:
            options = OptionCatalog.model_validate(tomli.load(f))

        concepts: dict[str, ConceptSpec] = {}
        concepts_dir = root / "concepts"
        if concepts_dir.is_dir():
            for concept_path in sorted(concepts_dir.glob("*.toml")):
                with concept_path.open("rb") as f:
                    raw = tomli.load(f)
                raw.setdefault("name", concept_path.stem)
                concept = ConceptSpec.model_validate(raw)
                concepts[concept.name] = concept

        return cls(simulation=simulation, roles=roles, options=options, concepts=concepts)


def load_logical(path: str | PathLike[str] | None = None) -> LogicalSpec:
    """Load the Layer 1 logical specification from ``path`` (default: packaged TOML files)."""
    return LogicalSpec.load(path)
