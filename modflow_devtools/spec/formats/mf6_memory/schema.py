"""Runtime Memory Manager / BMI encoding IDL for MODFLOW 6 (Layer 3b).

Each MODFLOW 6 component with runtime Memory Manager variables is described by a
separate ``MemoryComponentSpec`` file (``formats/mf6_memory/<component>.toml``),
decoupled from input-file wire syntax in Layer 3a (``formats/mf6_files/``).
"""

from __future__ import annotations

import json
import re
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import tomli
import tomli_w
from pydantic import (
    BaseModel,
    ConfigDict,
    SerializationInfo,
    TypeAdapter,
    computed_field,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic import (
    Field as PydanticField,
)

if TYPE_CHECKING:
    from modflow_devtools.spec.formats.mf6_files.schema import Mf6FileSpecs

CURRENT_MEMORY_SPEC_VERSION = "2.0.0.dev0"

_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
_DIM_RE = re.compile(r"^[A-Za-z_]\w*$")
_OVERWRITTEN_HOOKS = frozenset({"fc", "cq"})

Hook = Literal["ar", "mc", "rp", "ad", "fc", "ca", "cq"]
MemDtype = Literal["integer", "double", "string", "logical"]
DimScope = Literal["component", "model", "simulation"]


def _to_toml_safe(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_to_toml_safe(v) for v in value]
    if isinstance(value, list):
        return [_to_toml_safe(v) for v in value]
    if isinstance(value, dict):
        scalars = {
            k: _to_toml_safe(v) for k, v in value.items() if not isinstance(v, (dict, list, tuple))
        }
        composites = {
            k: _to_toml_safe(v) for k, v in value.items() if isinstance(v, (dict, list, tuple))
        }
        return {**scalars, **composites}
    return value


class RuntimeDim(BaseModel):
    """Named dimension established by MODFLOW 6 at runtime.

    Valid only in runtime memory array shapes, never in Layer 3a input-file
    shapes. ``set_in`` names the simulation hook in which the dimension is first
    established (e.g., ``"ar"`` at grid allocation, ``"rp"`` each stress period).
    """

    model_config = ConfigDict(extra="forbid")

    set_in: Hook
    scope: DimScope = "component"


class MemoryVariableBase(BaseModel):
    """Base model for a MODFLOW 6 runtime Memory Manager variable."""

    model_config = ConfigDict(extra="forbid")

    set_in: Hook | list[Hook] | None = None
    readonly: bool = False
    settable: bool | None = None
    logical_source: str | list[str] | None = None
    file_source: str | list[str] | None = None
    encoding_flags: list[str] | None = None
    description: str | None = None
    budget: str | None = None
    output: bool | None = None
    obs_type: str | None = None

    @field_validator("logical_source", "file_source")
    @classmethod
    def _check_source_nonempty(cls, v: str | list[str] | None) -> str | list[str] | None:
        if v is None:
            return None
        if isinstance(v, str):
            if not v:
                raise ValueError("Source reference must be a non-empty string")
            return v
        if not v:
            raise ValueError("Source reference list must be non-empty")
        for item in v:
            if not item:
                raise ValueError("Source reference list entries must be non-empty strings")
        return v

    @field_validator("encoding_flags")
    @classmethod
    def _check_encoding_flags(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        if not v:
            raise ValueError("encoding_flags must be non-empty when specified")
        seen: set[str] = set()
        for flag in v:
            if not _IDENT_RE.fullmatch(flag):
                raise ValueError(f"encoding_flags entry {flag!r} must be an option identifier")
            if flag in seen:
                raise ValueError(f"Duplicate encoding_flags entry {flag!r}")
            seen.add(flag)
        return v

    @model_validator(mode="after")
    def _check_mutability_invariants(self) -> MemoryVariableBase:
        hooks = {self.set_in} if isinstance(self.set_in, str) else set(self.set_in or [])
        overwritten = hooks & _OVERWRITTEN_HOOKS
        if overwritten and not self.readonly:
            raise ValueError(
                f"Variables with hook {sorted(overwritten)!r} are overwritten every "
                "formulate/calculate-flows step and must have readonly=True"
            )
        if self.readonly and self.settable is True:
            raise ValueError("A readonly memory variable cannot have settable=True")
        return self


class MemoryScalar(MemoryVariableBase):
    """Rank-0 runtime memory variable accessible via the MODFLOW 6 API."""

    type: MemDtype

    @property
    def dtype(self) -> MemDtype:
        """Return the scalar data type."""
        return self.type

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any, info: SerializationInfo) -> dict[str, Any]:
        data = handler(self)
        if "type" not in data:
            data = {"type": self.type, **data}
        return data


class MemoryArray(MemoryVariableBase):
    """Rank >= 1 runtime memory variable accessible via the MODFLOW 6 API."""

    type: Literal["array"] = PydanticField(default="array", frozen=True)
    dtype: MemDtype
    shape: list[str] = PydanticField(default_factory=list)

    @field_validator("shape")
    @classmethod
    def _check_shape_identifiers(cls, v: list[str]) -> list[str]:
        for elem in v:
            if not _DIM_RE.fullmatch(elem):
                raise ValueError(
                    f"MemoryArray shape element {elem!r} must be a plain dimension identifier"
                )
        return v

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any, info: SerializationInfo) -> dict[str, Any]:
        data = handler(self)
        if "type" not in data:
            data = {"type": "array", **data}
        return data


MemoryVariable = Annotated[
    MemoryScalar | MemoryArray,
    PydanticField(discriminator="type"),
]


class MemoryComponentSpec(BaseModel):
    """Runtime Memory Manager specification for a single MODFLOW 6 component."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str | None = CURRENT_MEMORY_SPEC_VERSION
    component: str
    runtime_dims: dict[str, RuntimeDim] | None = None
    variables: dict[str, MemoryVariable] = PydanticField(default_factory=dict)

    @field_validator("component")
    @classmethod
    def _check_component_nonempty(cls, v: str) -> str:
        if not v:
            raise ValueError("component name must be non-empty")
        return v

    @field_validator("runtime_dims")
    @classmethod
    def _check_runtime_dim_names(
        cls, v: dict[str, RuntimeDim] | None
    ) -> dict[str, RuntimeDim] | None:
        for dim_name in v or {}:
            if not _DIM_RE.fullmatch(dim_name):
                raise ValueError(f"Runtime dimension name {dim_name!r} must be an identifier")
        return v

    @field_validator("variables")
    @classmethod
    def _check_variable_names(cls, v: dict[str, MemoryVariable]) -> dict[str, MemoryVariable]:
        for var_name in v:
            if not _IDENT_RE.fullmatch(var_name):
                raise ValueError(f"Memory variable name {var_name!r} must be an identifier")
        return v

    def dump(self, **kwargs: Any) -> dict[str, Any]:
        """Serialize this component memory specification to a dictionary."""
        return self.model_dump(**kwargs)

    def dump_toml(self) -> str:
        """Serialize this component memory specification to TOML."""
        data = self.dump(exclude_none=True, exclude_defaults=True)
        if self.schema_version is not None:
            data["schema_version"] = self.schema_version
        data["component"] = self.component
        ordered = {
            "schema_version": data.pop("schema_version", CURRENT_MEMORY_SPEC_VERSION),
            "component": data.pop("component"),
            **data,
        }
        return tomli_w.dumps(_to_toml_safe(ordered))


class Mf6MemorySpecs(BaseModel):
    """Complete set of Layer 3b MODFLOW 6 runtime memory specifications."""

    model_config = ConfigDict(extra="forbid")

    components: dict[str, MemoryComponentSpec] = PydanticField(default_factory=dict)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def schema_version(self) -> str:
        """Return the schema version shared across all component memory specs."""
        for spec in self.components.values():
            if spec.schema_version is not None:
                return spec.schema_version
        return CURRENT_MEMORY_SPEC_VERSION

    @model_validator(mode="after")
    def _validate_collection(self) -> Mf6MemorySpecs:
        versions: set[str] = set()
        for key, spec in self.components.items():
            if key != spec.component:
                raise ValueError(
                    f"Memory spec key {key!r} does not match component {spec.component!r}"
                )
            if spec.schema_version is not None:
                versions.add(spec.schema_version)
        if len(versions) > 1:
            raise ValueError(
                f"All memory specs must share the same schema_version; found: {sorted(versions)}"
            )
        return self

    def local_runtime_dims(self, component_name: str) -> set[str]:
        """Return runtime dimension names declared directly on ``component_name``."""
        spec = self.components.get(component_name)
        if spec is None or not spec.runtime_dims:
            return set()
        return set(spec.runtime_dims.keys())

    def runtime_dims_for(self, component_name: str, file_specs: Mf6FileSpecs) -> set[str]:
        """Return all runtime dimension names visible to ``component_name``."""
        visible = self.local_runtime_dims(component_name)
        if component_name not in file_specs.components:
            return visible
        for cname, spec in self.components.items():
            if cname == component_name or not spec.runtime_dims:
                continue
            if cname not in file_specs.components:
                continue
            for dim_name, dim in spec.runtime_dims.items():
                if file_specs.dim_visible_to(cname, component_name, dim.scope):
                    visible.add(dim_name)
        return visible

    def all_dims_for(self, component_name: str, file_specs: Mf6FileSpecs) -> set[str]:
        """Return all input and runtime dimension names visible to ``component_name``."""
        input_dims = (
            file_specs.input_dims(component_name)
            if component_name in file_specs.components
            else set()
        )
        return input_dims | self.runtime_dims_for(component_name, file_specs)

    def settable_variables(self, component_name: str) -> dict[str, MemoryVariable]:
        """Return memory variables marked ``settable=True`` for ``component_name``."""
        spec = self.components.get(component_name)
        if spec is None:
            return {}
        return {k: v for k, v in spec.variables.items() if v.settable is True}

    def encoded_variables(self, component_name: str) -> dict[str, list[str]]:
        """Return ``{var: encoding_flags}`` for layout-encoded variables on ``component_name``."""
        spec = self.components.get(component_name)
        if spec is None:
            return {}
        return {k: list(v.encoding_flags) for k, v in spec.variables.items() if v.encoding_flags}

    @classmethod
    def load(cls, path: str | PathLike[str]) -> Mf6MemorySpecs:
        """Load Layer 3b TOML or JSON component memory files from ``path``."""
        root = Path(path).expanduser().resolve()
        toml_paths = sorted(root.glob("*.toml"))
        json_paths = sorted(p for p in root.glob("*.json") if p.name != "schema.json")
        specs: dict[str, Any] = {}
        if toml_paths:
            for p in toml_paths:
                with p.open("rb") as f:
                    data = tomli.load(f)
                specs[data["component"]] = data
        elif json_paths:
            for p in json_paths:
                with p.open(encoding="utf-8") as f:
                    data = json.load(f)
                specs[data["component"]] = data
        return cls(components=specs)

    def dump_dir(self, path: str | PathLike[str]) -> list[Path]:
        """Write one ``<component>.toml`` file per component into ``path``."""
        out_dir = Path(path)
        out_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for name, spec in sorted(self.components.items()):
            dest = out_dir / f"{name}.toml"
            dest.write_text(spec.dump_toml(), encoding="utf-8")
            written.append(dest)
        return written


def component_json_schema() -> dict[str, Any]:
    """Generate the JSON Schema for a Layer 3b ``MemoryComponentSpec``."""
    return TypeAdapter(MemoryComponentSpec).json_schema()
