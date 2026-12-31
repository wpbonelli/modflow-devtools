"""Runtime Memory Manager / BMI types for MODFLOW 6 component specifications."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    PlainSerializer,
    SerializationInfo,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic import (
    Field as PydanticField,
)

_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
_DIM_RE = re.compile(r"^[A-Za-z_]\w*$")
_OVERWRITTEN_HOOKS = frozenset({"fc", "cq"})

Hook = Literal["ar", "mc", "rp", "ad", "fc", "ca", "cq"]
MemoryDtype = Literal["integer", "double", "string", "logical"]
DimScope = Literal["component", "model", "simulation"]


class RuntimeDim(BaseModel):
    """Runtime-only dimension (valid in memory shapes, not input-file shapes)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    set_in: Hook
    scope: DimScope = "component"


RuntimeDimT = Annotated[
    RuntimeDim,
    BeforeValidator(
        lambda v: {"set_in": v} if isinstance(v, str) else v,
        json_schema_input_type=Hook | RuntimeDim,
    ),
    PlainSerializer(lambda dim: dim.set_in if dim.scope == "component" else dim.model_dump()),
]


class MemoryVariableBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    set_in: Hook | list[Hook] | None = None
    settable: bool = False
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
        if overwritten and self.settable:
            raise ValueError(
                f"Variables with hook {sorted(overwritten)!r} are overwritten every "
                "formulate/calculate-flows step and cannot have settable=True"
            )
        return self


class MemoryScalar(MemoryVariableBase):
    type: MemoryDtype

    @property
    def dtype(self) -> MemoryDtype:
        return self.type

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any, info: SerializationInfo) -> dict[str, Any]:
        data = handler(self)
        data.pop("type", None)
        return {"type": self.type, **data}


class MemoryArray(MemoryVariableBase):
    type: Literal["array"] = PydanticField(default="array", frozen=True)
    dtype: MemoryDtype
    shape: list[str] = PydanticField(default_factory=list)

    @field_validator("shape")
    @classmethod
    def _check_shape_identifiers(cls, v: list[str]) -> list[str]:
        for elem in v:
            if not _DIM_RE.fullmatch(elem):
                raise ValueError(
                    f"Array shape element {elem!r} must be a plain dimension identifier"
                )
        return v

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any, info: SerializationInfo) -> dict[str, Any]:
        data = handler(self)
        data.pop("type", None)
        return {"type": "array", **data}


MemoryVariable = Annotated[
    MemoryScalar | MemoryArray,
    PydanticField(discriminator="type"),
]
