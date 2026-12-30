"""Unified MODFLOW 6 specification schema (logical, input-file, and runtime memory)."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from itertools import combinations
from os import PathLike
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import tomli
import tomli_w
from boltons.dictutils import OMD
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    PlainSerializer,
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
from pydantic.json_schema import SkipJsonSchema

from modflow_devtools.spec._common import CURRENT_SPEC_VERSION, to_toml_safe
from modflow_devtools.spec.memory import DimScope, MemoryVariable, RuntimeDim

_DEFAULT_COMMON_PATH = Path(__file__).parent / "common.toml"
_SCHEMA_JSON_NAMES = frozenset({"schema.json", "common.schema.json"})

_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
_DIM_RE = re.compile(r"^[A-Za-z_]\w*$")
_LEN_CALL_RE = re.compile(r"^len\([A-Za-z_]\w*\)$")
_LOCAL_LOOKUP_RE = re.compile(r"^(\w+)\.(\w+)\((\w+)\)$")
_BOUND_RE = re.compile(r"^[<>]=?")
_ARITH_RE = re.compile(r"^([A-Za-z_]\w*)\s*([+-])\s*(\d+)$")

_SHAPE_FORMS = (
    "must be a dim reference (^[A-Za-z_]\\w*$), an arithmetic offset "
    "(dim [+-] integer), or a local row-level lookup (block.column(fk_field)), "
    "optionally prefixed by a bound (<, <=, >, >=)"
)

OptionLabel = Literal["logical", "layout", "directive", "mixed"]
RoleKeyKind = Literal["index", "pk", "ncpl_align"]
Index = bool | Literal["signed"]
CellModel = Literal["model1", "model2"] | None
PeriodPersistence = Literal["none", "replace", "per_array", "per_setting"]


class Option(BaseModel):
    """Classification of an option field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: OptionLabel
    affects_values: bool = False
    """Whether the option changes what stored values of other fields mean."""
    notes: str | None = None


class Role(BaseModel):
    """Cross-component interface definition in ``common.toml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key_kind: RoleKeyKind
    gate_option: str | None = None
    description: str | None = None


class RoleImplementation(BaseModel):
    """How a component implements a cross-component role."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str | None = None
    bound: str | None = None
    kind: Literal["ncpl"] | None = None
    when: str | None = None

    @model_validator(mode="after")
    def _validate_exactly_one_source(self) -> RoleImplementation:
        sources = [self.path is not None, self.bound is not None, self.kind is not None]
        if sum(sources) != 1:
            raise ValueError(
                "RoleImplementation requires exactly one of 'path', 'bound', or 'kind'"
            )
        if self.path is not None:
            parts = self.path.split(".")
            if len(parts) != 2 or not all(_IDENT_RE.match(p) for p in parts):
                raise ValueError(
                    f"RoleImplementation path {self.path!r} must have form 'block.field'"
                )
        if self.bound is not None and not _IDENT_RE.match(self.bound):
            raise ValueError(
                f"RoleImplementation bound {self.bound!r} must be a dimension identifier"
            )
        if self.when is not None and not _IDENT_RE.match(self.when):
            raise ValueError(f"RoleImplementation when {self.when!r} must be an option identifier")
        return self


def _load_role_implementation(value: Any) -> Any:
    if isinstance(value, str):
        if value.startswith("<="):
            return {"bound": value[2:]}
        if value == "ncpl":
            return {"kind": value}
        return {"path": value}
    return value


def _dump_role_implementation(impl: RoleImplementation) -> Any:
    if impl.when is None:
        if impl.path is not None:
            return impl.path
        if impl.bound is not None:
            return f"<={impl.bound}"
        if impl.kind is not None:
            return impl.kind
    return impl.model_dump(exclude_none=True)


RoleImplementationT = Annotated[
    RoleImplementation,
    BeforeValidator(_load_role_implementation, json_schema_input_type=str | RoleImplementation),
    PlainSerializer(_dump_role_implementation),
]


class Variant(BaseModel):
    """Links an alternate-encoding package to its canonical base component."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base: str
    option: str


class Common(BaseModel):
    """Corpus-level shared metadata stored in ``common.toml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = CURRENT_SPEC_VERSION
    roles: dict[str, Role] = PydanticField(default_factory=dict)
    options: dict[str, Option] = PydanticField(default_factory=dict)

    def dump_toml(self) -> str:
        raw = self.model_dump(exclude_defaults=True, exclude_none=True)
        raw["schema_version"] = self.schema_version
        return tomli_w.dumps(to_toml_safe(raw))

    @classmethod
    def load(cls, path: str | PathLike[str] | None = None) -> Common:
        target = _DEFAULT_COMMON_PATH if path is None else Path(path).expanduser().resolve()
        if target.is_dir():
            if (target / "common.toml").is_file():
                target = target / "common.toml"
            elif (target / "common.json").is_file():
                target = target / "common.json"
            else:
                raise FileNotFoundError(f"No common.toml or common.json found in {target}")
        if not target.is_file():
            raise FileNotFoundError(f"Common spec file does not exist: {target}")
        if target.suffix == ".json":
            with target.open("r", encoding="utf-8") as f:
                data = json.load(f)
        else:
            with target.open("rb") as f:
                data = tomli.load(f)
        return cls.model_validate(data)


def load_common(path: str | PathLike[str] | None = None) -> Common:
    """Load corpus-level shared metadata (bundled ``common.toml`` by default)."""
    return Common.load(path)


class InputFieldBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    longname: str | None = None
    description: str | None = None
    optional: bool = False
    when: str | None = None
    default: Any | None = None
    developmode: bool = False
    netcdf: bool = False
    tagged: bool = True
    removed: str | None = None
    deprecated: str | None = None
    label: OptionLabel | None = None
    affects_values: bool = False
    notes: str | None = None

    @field_validator("when")
    @classmethod
    def _check_when(cls, v: str | None) -> str | None:
        if v is not None and not _IDENT_RE.match(v):
            raise ValueError(f"when {v!r} must be a local option identifier")
        return v

    @field_validator("default", mode="before")
    @classmethod
    def _freeze_default(cls, v: Any) -> Any:
        def freeze(x: Any) -> Any:
            return tuple(freeze(i) for i in x) if isinstance(x, list) else x

        return freeze(v)

    @model_validator(mode="after")
    def _check_option_attrs(self) -> InputFieldBase:
        if self.label is None and (self.affects_values or self.notes is not None):
            raise ValueError(
                f"{type(self).__name__} {self.name!r}: affects_values and notes require label"
            )
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any, info: SerializationInfo) -> dict[str, Any]:
        data = handler(self)
        if info.context and info.context.get("strip_names"):
            data.pop("name", None)
        if "type" not in data and "type" in type(self).model_fields:
            data = {"type": getattr(self, "type"), **data}
        return data

    def dump(self, *, strip_names: bool = True, **kwargs: Any) -> dict[str, Any]:
        if strip_names:
            kwargs["context"] = {**(kwargs.get("context") or {}), "strip_names": True}
        return self.model_dump(**kwargs)

    def dump_json(self, *, strip_names: bool = True, **kwargs: Any) -> str:
        if strip_names:
            kwargs["context"] = {**(kwargs.get("context") or {}), "strip_names": True}
        return self.model_dump_json(**kwargs)

    def render(self, *, inline: bool = False) -> str:
        return _render_field(cast("InputField", self), inline=inline)


class _DerivedTagged(InputFieldBase):
    """Field whose ``tagged`` flag is derived from its structure rather than declared."""

    tagged: SkipJsonSchema[bool] = PydanticField(default=False, exclude=True)

    def _derive_tagged(self) -> bool:
        raise NotImplementedError

    @model_validator(mode="after")
    def _set_tagged(self) -> _DerivedTagged:
        tagged = self._derive_tagged()
        if "tagged" in self.model_fields_set and self.tagged != tagged:
            raise ValueError(
                f"{type(self).__name__} {self.name!r}: tagged={self.tagged!r} contradicts "
                f"its type, which {'begins' if tagged else 'does not begin'} with a keyword"
            )
        object.__setattr__(self, "tagged", tagged)
        return self

    def model_copy(
        self, *, update: Mapping[str, Any] | None = None, deep: bool = False
    ) -> _DerivedTagged:
        if update and "tagged" in update:
            raise ValueError(
                f"{type(self).__name__} {self.name!r}: tagged is derived, not settable"
            )
        copy = super().model_copy(update=update, deep=deep)
        object.__setattr__(copy, "tagged", copy._derive_tagged())
        return copy


class Keyword(_DerivedTagged):
    type: Literal["keyword"] = PydanticField(default="keyword", frozen=True)
    aliases: list[str] = []

    def _derive_tagged(self) -> bool:
        return True


class PrimaryKey(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: str | None = None

    @field_validator("scope")
    @classmethod
    def _check_scope(cls, v: str | None) -> str | None:
        if v is not None and not _IDENT_RE.match(v):
            raise ValueError(f"pk scope {v!r} must be a sibling column identifier")
        return v


class ForeignKey(BaseModel):
    """Local foreign key within one component file (``block.field`` or ``<=dim``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str | None = None
    bound: str | None = None
    scope: str | None = None

    @field_validator("path")
    @classmethod
    def _check_path(cls, v: str | None) -> str | None:
        if v is None:
            return v
        parts = v.split(".")
        if len(parts) != 2 or not all(_IDENT_RE.match(p) for p in parts):
            raise ValueError(
                f"fk path {v!r} must be a local 'block.field' path "
                "(input fields hold no references to other components)"
            )
        return v

    @field_validator("bound")
    @classmethod
    def _check_bound(cls, v: str | None) -> str | None:
        if v is not None and not _IDENT_RE.match(v):
            raise ValueError(f"fk bound {v!r} must be a dimension name")
        return v

    @field_validator("scope")
    @classmethod
    def _check_scope(cls, v: str | None) -> str | None:
        if v is not None and not _IDENT_RE.match(v):
            raise ValueError(f"fk scope {v!r} must be a sibling column identifier")
        return v

    @model_validator(mode="after")
    def _check_form(self) -> ForeignKey:
        if (self.path is None) == (self.bound is None):
            raise ValueError("a local fk needs exactly one of path and bound")
        if self.bound is not None and self.scope is not None:
            raise ValueError("a bound fk takes no scope")
        return self

    @property
    def simple(self) -> bool:
        return self.scope is None

    @property
    def block(self) -> str | None:
        return self.path.split(".")[0] if self.path is not None else None

    @property
    def field(self) -> str | None:
        return self.path.split(".")[1] if self.path is not None else None


def _load_pk(v: Any) -> Any:
    if isinstance(v, bool):
        return PrimaryKey() if v else None
    return v


def _load_fk(v: Any) -> Any:
    if isinstance(v, str):
        return ForeignKey(bound=v[2:]) if v.startswith("<=") else ForeignKey(path=v)
    return v


def _dump_pk(key: PrimaryKey) -> Any:
    return True if key.scope is None else key.model_dump(exclude_none=True)


def _dump_fk(key: ForeignKey) -> Any:
    if not key.simple:
        return key.model_dump(exclude_none=True)
    return key.path if key.bound is None else f"<={key.bound}"


PK = Annotated[
    PrimaryKey | None,
    BeforeValidator(_load_pk, json_schema_input_type=bool | PrimaryKey | None),
    PlainSerializer(_dump_pk, when_used="unless-none"),
]
FK = Annotated[
    ForeignKey | None,
    BeforeValidator(_load_fk, json_schema_input_type=str | ForeignKey | None),
    PlainSerializer(_dump_fk, when_used="unless-none"),
]


class String(InputFieldBase):
    type: Literal["string"] = PydanticField(default="string", frozen=True)
    valid: list[str] | None = None
    case_sensitive: bool = False
    time_series: bool = False
    pk: PK = None
    fk: FK = None
    dynamic: bool = False

    @model_validator(mode="after")
    def _check_dynamic(self) -> String:
        if not self.dynamic:
            return self
        if self.tagged:
            raise ValueError(
                f"String {self.name!r}: dynamic requires tagged=False (its value is the keyword)"
            )
        if self.fk is None or self.fk.path is None or self.fk.scope is not None:
            raise ValueError(
                f"String {self.name!r}: dynamic requires an unscoped local fk path "
                "(e.g. 'options.auxiliary')"
            )
        return self


class Integer(InputFieldBase):
    type: Literal["integer"] = PydanticField(default="integer", frozen=True)
    valid: list[int] | None = None
    time_series: bool = False
    index: Index = False
    pk: PK = None
    fk: FK = None
    allow_zero: bool = False

    @model_validator(mode="after")
    def _check_allow_zero(self) -> Integer:
        if self.allow_zero and (self.fk is None or self.index is not True):
            raise ValueError(
                f"Integer {self.name!r}: allow_zero requires a local fk and index=true"
            )
        return self


class Double(InputFieldBase):
    type: Literal["double"] = PydanticField(default="double", frozen=True)
    time_series: bool = False


class CellID(InputFieldBase):
    type: Literal["cellid"] = PydanticField(default="cellid", frozen=True)
    model: CellModel = None
    allow_zero: bool = False


class File(InputFieldBase):
    type: Literal["file"] = PydanticField(default="file", frozen=True)
    direction: Literal["in", "out"]
    mode_keyword: bool = True
    component: str | list[str] | None = None
    component_ftype: str | None = None
    hosts: dict[str, str] | None = None

    @model_validator(mode="after")
    def _check_hosts(self) -> File:
        if self.hosts is None:
            return self
        if not self.hosts:
            raise ValueError(f"File {self.name!r}: hosts must not be empty when set")
        if self.direction != "in" or self.component is None:
            raise ValueError(
                f"File {self.name!r}: hosts requires direction='in' and a bound component"
            )
        for child_attr, sibling in self.hosts.items():
            if not _IDENT_RE.match(child_attr):
                raise ValueError(
                    f"File {self.name!r}: hosts key {child_attr!r} must be an identifier"
                )
            if not _IDENT_RE.match(sibling):
                raise ValueError(
                    f"File {self.name!r}: hosts sibling {sibling!r} must be an identifier"
                )
            if sibling == self.name:
                raise ValueError(
                    f"File {self.name!r}: hosts cannot reference the file field itself"
                )
        return self


Scalar = Annotated[
    Keyword | String | Integer | Double | CellID | File,
    PydanticField(discriminator="type"),
]


class Array(InputFieldBase):
    type: Literal["array"] = PydanticField(default="array", frozen=True)
    dtype: Literal["keyword", "integer", "double", "string", "cellid"]
    shape: list[str] = []
    time_series: bool = False
    layered: bool = False
    index: Index = False
    fk: FK = None
    model: CellModel = None
    allow_zero: bool = False

    @model_validator(mode="after")
    def _check_array_attrs(self) -> Array:
        if self.index and self.dtype != "integer":
            raise ValueError(
                f"Array {self.name!r}: index={self.index!r} requires dtype='integer', "
                f"got {self.dtype!r}"
            )
        if self.dtype != "cellid":
            for attr in ("model", "allow_zero"):
                if getattr(self, attr):
                    raise ValueError(
                        f"Array {self.name!r}: {attr} requires dtype='cellid', got {self.dtype!r}"
                    )
        else:
            for attr in ("time_series", "layered", "netcdf"):
                if getattr(self, attr):
                    raise ValueError(
                        f"Array {self.name!r}: {attr} is not valid with dtype='cellid'"
                    )
        if self.fk is not None:
            if self.dtype not in ("integer", "string"):
                raise ValueError(
                    f"Array {self.name!r}: fk requires dtype='integer' or 'string', "
                    f"got {self.dtype!r}"
                )
            if self.fk.path is None or self.fk.scope is not None:
                raise ValueError(
                    f"Array {self.name!r}: an array's fk must be an unscoped local path"
                )
        return self


class Record(_DerivedTagged):
    type: Literal["record"] = PydanticField(default="record", frozen=True)
    fields: dict[str, Scalar | Array | Record | Union] = PydanticField(default_factory=dict)

    def _derive_tagged(self) -> bool:
        return _item_tags(self) is not None

    @model_validator(mode="after")
    def _check_dynamic_leads(self) -> Record:
        later = [n for n, f in list(self.fields.items())[1:] if _is_dynamic_key(f)]
        if later:
            raise ValueError(
                f"Record {self.name!r}: only the first field may be dynamic, got {later!r}"
            )
        return self

    @property
    def children(self) -> dict[str, InputField]:
        return cast("dict[str, InputField]", self.fields)


class Union(_DerivedTagged):
    type: Literal["union"] = PydanticField(default="union", frozen=True)
    arms: dict[str, Scalar | Array | Record] = PydanticField(default_factory=dict)

    def _derive_tagged(self) -> bool:
        return _item_tags(self) is not None

    @property
    def children(self) -> dict[str, InputField]:
        return cast("dict[str, InputField]", self.arms)


def _is_dynamic_key(field: InputField | None) -> bool:
    return isinstance(field, String) and field.dynamic


def _leads_with_dynamic_key(form: InputField) -> bool:
    return isinstance(form, Record) and _is_dynamic_key(next(iter(form.fields.values()), None))


def _item_tags(item: Record | Union) -> list[str] | None:
    tags: list[str] = []
    forms: list[InputField] = [item] if isinstance(item, Record) else list(item.arms.values())
    for form in forms:
        if _leads_with_dynamic_key(form):
            continue
        if not (form_tags := _leading_tags(form, every_line=True)):
            return None
        tags.extend(form_tags)
    return tags


def _leading_tags(field: InputField, *, every_line: bool = False) -> list[str]:
    match field:
        case Keyword():
            return [field.name, *field.aliases]
        case String() | Integer() | Double() | CellID() | Array() | File():
            return [field.name] if field.tagged else []
        case Record():
            first = next(iter(field.fields.values()), None)
            return _leading_tags(first, every_line=every_line) if first is not None else []
        case Union():
            arm_tags = [_leading_tags(arm, every_line=every_line) for arm in field.arms.values()]
            if every_line and not all(arm_tags):
                return []
            return [t for tags in arm_tags for t in tags]
        case List():
            return field.item_tags


class List(_DerivedTagged):
    type: Literal["list"] = PydanticField(default="list", frozen=True)
    item: Record | Union
    shape: list[str] = []

    def _derive_tagged(self) -> bool:
        return self.item.tagged

    @property
    def item_tags(self) -> list[str]:
        return _item_tags(self.item) or []

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any, info: SerializationInfo) -> dict[str, Any]:
        data = handler(self)
        if info.context and info.context.get("strip_names"):
            data.pop("name", None)
            if isinstance(data.get("item"), dict):
                data["item"] = {"name": self.item.name, **data["item"]}
        if "type" not in data:
            data = {"type": "list", **data}
        return data

    @model_validator(mode="after")
    def _check_shape_length(self) -> List:
        if len(self.shape) > 1:
            raise ValueError(
                f"List {self.name!r}: shape must have at most one element "
                f"(lists are 1-dimensional), got {self.shape!r}"
            )
        return self

    @property
    def children(self) -> dict[str, InputField]:
        return self.item.children


InputField = Annotated[
    Keyword | String | Integer | Double | CellID | File | Array | Record | Union | List,
    PydanticField(discriminator="type"),
]

Record.model_rebuild()
Union.model_rebuild()
List.model_rebuild()


def _collect_fields(
    fields: Mapping[str, InputField], items: list[tuple[str, InputField]], *, recurse: bool
) -> None:
    for name, field in fields.items():
        items.append((name, field))
        if recurse and isinstance(field, (Record, Union, List)):
            _collect_fields(field.children, items, recurse=True)


def _render_shape(field: Array) -> str:
    shape = ["ncelldim", *field.shape] if field.dtype == "cellid" else field.shape
    return f"({', '.join(shape)})" if shape else ""


def _render_file(field: File) -> str:
    path = f"<{field.name}>"
    if field.mode_keyword:
        path = f"{'FILEIN' if field.direction == 'in' else 'FILEOUT'} {path}"
    return _tag(field, path)


def _tag(field: InputField, inner: str) -> str:
    return f"{field.name.upper()} {inner}" if field.tagged else inner


def _ts_token(token: str, *, time_series: bool) -> str:
    return f"<@{token}@>" if time_series else f"<{token}>"


def _keyed_array(record: Record) -> Array | None:
    if not _leads_with_dynamic_key(record) or len(record.fields) != 2:
        return None
    array = list(record.fields.values())[1]
    return array if isinstance(array, Array) and array.shape else None


def _render_array_body(field: Array, name_line: str) -> str:
    if field.layered:
        name_line += " [LAYERED]"
    if field.netcdf:
        name_line += " $[NETCDF]$"
    return f"{name_line}\n  <{field.name}{_render_shape(field)}> -- READARRAY"


def _render_rows(item: Record | Union) -> list[str]:
    if isinstance(item, Record):
        if (array := _keyed_array(item)) is not None:
            key = next(iter(item.fields.values()))
            return [_render_array_body(array, f"<{key.name}>")]
        return [" ".join(_render_field(f, inline=True) for f in item.fields.values())]
    if all(isinstance(arm, Record) for arm in item.arms.values()):
        return [
            f"[{' '.join(_render_field(f, inline=True) for f in arm.fields.values())}]"
            for arm in item.arms.values()
            if isinstance(arm, Record)
        ]
    return [f"<{item.name}>"]


def _render_field(field: InputField, *, inline: bool = False) -> str:
    def _wrap(token: str) -> str:
        return f"[{token}]" if field.optional or field.when else token

    match field:
        case Keyword():
            return _wrap(field.name.upper())
        case String() | Integer() | Double():
            token = _ts_token(field.name, time_series=field.time_series)
            return _wrap(_tag(field, token))
        case CellID():
            return _wrap(_tag(field, f"<{field.name}(ncelldim)>"))
        case File():
            return _wrap(_render_file(field))
        case Array():
            if inline or not field.shape:
                token = _ts_token(
                    f"{field.name}{_render_shape(field)}", time_series=field.time_series
                )
                return _wrap(_tag(field, token))
            return _wrap(_render_array_body(field, field.name.upper()))
        case Record():
            return _wrap(" ".join(_render_field(f, inline=True) for f in field.fields.values()))
        case Union():
            if inline:
                return _wrap(f"<{field.name}>")
            lines = []
            for arm in field.arms.values():
                inner = (
                    " ".join(_render_field(f, inline=True) for f in arm.fields.values())
                    if isinstance(arm, Record)
                    else (arm.name.upper() if isinstance(arm, Keyword) else f"<{arm.name}>")
                )
                lines.append(_wrap(inner))
            return "\n".join(lines)
        case List():
            if inline:
                raise ValueError(f"List field {field.name!r} has no inline form")
            rows = _render_rows(field.item)
            if field.tagged and isinstance(field.item, Record):
                rows = [_wrap(row) for row in rows]
            if len(rows) > 1:
                return "\n".join(rows)
            return f"{rows[0]}\n{rows[0]}\n..."


def _should_render(field: InputField, *, developmode: bool) -> bool:
    if field.removed is not None or field.deprecated is not None:
        return False
    return developmode or not field.developmode


def _render_block(block: Block, indent: str = "  ", *, developmode: bool = False) -> str:
    begin = f"BEGIN {block.name.upper()}"
    if block.header is not None:
        begin = f"{begin} {block.header.field.render(inline=True)}"
    lines = [begin]
    for field in block.fields.values():
        if not _should_render(field, developmode=developmode):
            continue
        lines.extend(f"{indent}{line}" for line in field.render().split("\n"))
    lines.append(f"END {block.name.upper()}")
    return "\n".join(lines)


class InputDim(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str
    scope: DimScope = "component"


def _parents_as_set(parent: str | list[str] | None) -> set[str]:
    if parent is None:
        return set()
    return {parent} if isinstance(parent, str) else set(parent)


def admits(selector: str | list[str] | None, component: ComponentBase) -> bool:
    """Return whether ``selector`` matches ``component`` by name, type, subtype, or ``'*'``."""
    names = {component.name, getattr(component, "type", None), getattr(component, "subtype", None)}
    return any(t == "*" or t in names for t in _parents_as_set(selector))


def _term_rank(term: str, components: Mapping[str, ComponentBase]) -> int:
    if term in components:
        return 0
    if term in ("model", "package", "simulation"):
        return 2
    return 1


def covering_selector(
    linkers: list[ComponentBase], components: Mapping[str, ComponentBase]
) -> str | list[str]:
    """Return the simplest selector admitting every component in ``linkers``."""
    if not linkers:
        raise ValueError("No linkers to cover")
    terms = sorted(
        {
            t
            for c in linkers
            for t in (c.name, getattr(c, "subtype", None), getattr(c, "type", None))
            if t is not None
        },
        key=lambda t: (_term_rank(t, components), t),
    )
    for k in range(1, len(terms) + 1):
        covers = [
            combo
            for combo in combinations(terms, k)
            if all(admits(list(combo), c) for c in linkers)
        ]
        if covers:
            best = min(covers, key=lambda combo: sorted(_term_rank(t, components) for t in combo))
            return best[0] if k == 1 else list(best)
    raise AssertionError("unreachable: the linkers' own names always cover them")


def _receives_from(
    requester_parent: str | list[str] | None,
    provider_parent: str | list[str] | None,
    requester_name: str | None = None,
) -> bool:
    provider_parents = _parents_as_set(provider_parent)
    model_contexts = {p for p in provider_parents if p.endswith("-nam") and p != "sim-nam"}
    if not model_contexts:
        return False
    if requester_name is not None and requester_name in model_contexts:
        return True
    for rp in _parents_as_set(requester_parent):
        if rp in ("model", "package", "*") or rp in model_contexts:
            return True
    return False


def _names_in_expr(expr: str) -> set[str]:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise ValueError(f"Invalid expression {expr!r}: {e}") from e

    excluded_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for child in ast.walk(node.func):
                excluded_ids.add(id(child))
            if isinstance(node.func, ast.Name) and node.func.id in ("sum", "len"):
                for arg in node.args:
                    for child in ast.walk(arg):
                        excluded_ids.add(id(child))
    return {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and id(node) not in excluded_ids
    }


def _validate_sum_call(call: ast.Call, component: ComponentBase, expr: str) -> None:
    if len(call.args) != 1:
        raise ValueError(f"sum() in dims must have exactly one argument in {expr!r}")
    arg = call.args[0]
    if not isinstance(arg, ast.Attribute):
        raise ValueError(f"sum() argument must be an attribute expression in {expr!r}")
    col_name = arg.attr
    if isinstance(arg.value, ast.Name):
        list_name = arg.value.id
        block_qualifier: str | None = None
    elif isinstance(arg.value, ast.Attribute) and isinstance(arg.value.value, ast.Name):
        block_qualifier = arg.value.value.id
        list_name = arg.value.attr
    else:
        raise ValueError(f"Unrecognized sum() form in {expr!r}")

    found_block: str | None = None
    found_list: List | None = None
    for block_name, block in (component.blocks or {}).items():
        f = block.fields.get(list_name)
        if isinstance(f, List):
            found_block = block_name
            found_list = f
            break
    if found_list is None:
        raise ValueError(f"sum() references unknown list field {list_name!r} in {expr!r}")
    if block_qualifier is not None and block_qualifier != found_block:
        raise ValueError(
            f"sum() block qualifier {block_qualifier!r} does not match "
            f"actual block {found_block!r} in {expr!r}"
        )
    item = found_list.item
    item_fields: Mapping[str, InputField] = item.fields if isinstance(item, Record) else item.arms
    col_field = item_fields.get(col_name)
    if col_field is None:
        raise ValueError(
            f"sum() column {col_name!r} not found in {list_name!r} item fields in {expr!r}"
        )
    if not isinstance(col_field, Integer):
        raise ValueError(
            f"sum() column {col_name!r} is {type(col_field).__name__}, must be Integer in {expr!r}"
        )


def _validate_len_call(call: ast.Call, expr: str) -> None:
    if len(call.args) != 1:
        raise ValueError(f"len() in dims must have exactly one argument in {expr!r}")
    if not isinstance(call.args[0], ast.Name):
        raise ValueError(f"len() argument must be a field name in {expr!r}")


def _resolve_derived_dims(component: ComponentBase, known_dims: set[str]) -> list[str]:
    all_dims = component.dims or {}
    if not all_dims:
        return []
    local_dim_names = set(all_dims.keys())
    deps: dict[str, set[str]] = {}
    for name, dim_def in all_dims.items():
        value = dim_def.value
        try:
            tree = ast.parse(value, mode="eval")
        except SyntaxError as e:
            raise ValueError(f"Invalid dims {name!r}: {value!r}: {e}") from e
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "len":
                    _validate_len_call(node, value)
                elif node.func.id == "sum":
                    _validate_sum_call(node, component, value)
        if _DIM_RE.fullmatch(value):
            if value != name:
                raise ValueError(
                    f"dims {name!r}: a bare field name must be the dim's own name, got {value!r}"
                )
            field = component.get_fields().get(value)
            if field is None:
                raise ValueError(f"dims {name!r}: field {value!r} not found in component")
            if not isinstance(field, Integer):
                raise ValueError(
                    f"dims {name!r}: field {value!r} is {type(field).__name__}, "
                    f"must be Integer (use len({value}) for array fields)"
                )
            deps[name] = set()
        elif _LEN_CALL_RE.fullmatch(value):
            deps[name] = set()
        else:
            operands = _names_in_expr(value)
            for op in operands:
                if op not in known_dims and op not in local_dim_names:
                    raise ValueError(f"dims {name!r} operand {op!r} is not a known dimension")
            deps[name] = operands & local_dim_names - {name}

    in_degree = dict.fromkeys(local_dim_names, 0)
    dependents: dict[str, set[str]] = {n: set() for n in local_dim_names}
    for name, dep_set in deps.items():
        for dep in dep_set:
            in_degree[name] += 1
            dependents[dep].add(name)

    queue = [n for n, d in in_degree.items() if d == 0]
    order: list[str] = []
    while queue:
        n = queue.pop(0)
        order.append(n)
        for dependent in dependents[n]:
            in_degree[dependent] -= 1
            if in_degree[dependent] == 0:
                queue.append(dependent)
    if len(order) != len(local_dim_names):
        cyclic = {n for n, d in in_degree.items() if d > 0}
        raise ValueError(f"Cycle in dims: {cyclic}")
    return order


class _DimExprs:
    def __init__(self, dims: Mapping[str, str] | None, lookup: Callable[[str], Any] | None):
        self.dims = dims or {}
        self.lookup = lookup or (lambda _: None)

    def parse(self, expr: str) -> ast.expr:
        if _BOUND_RE.match(expr):
            raise ValueError(f"{expr!r} is bounded; split off the bound with split_bound")
        try:
            return ast.parse(expr, mode="eval").body
        except SyntaxError as e:
            raise ValueError(f"invalid expression {expr!r}: {e}") from e

    def dim(self, name: str, seen: frozenset[str]) -> tuple[str, ast.expr] | None:
        expr = self.dims.get(name, name)
        if expr == name:
            return None
        if name in seen:
            raise ValueError(f"cycle in dims at {name!r}")
        return expr, self.parse(expr)

    def path(self, node: ast.expr, expr: str) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return f"{self.path(node.value, expr)}.{node.attr}"
        raise ValueError(f"unsupported argument in {expr!r}: {ast.unparse(node)!r}")

    def evaluate(self, node: ast.expr, seen: frozenset[str], expr: str) -> int | None:
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.Name):
            if (d := self.dim(node.id, seen)) is None:
                v = self.lookup(node.id)
                return None if v is None else int(v)
            return self.evaluate(d[1], seen | {node.id}, d[0])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            v = self.evaluate(node.operand, seen, expr)
            return None if v is None else -v
        if isinstance(node, ast.BinOp) and isinstance(
            node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv)
        ):
            a, b = self.evaluate(node.left, seen, expr), self.evaluate(node.right, seen, expr)
            if a is None or b is None:
                return None
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if isinstance(node.op, ast.Div) and a % b:
                raise ValueError(f"{a} / {b} is not an integer in {expr!r}")
            return a // b
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("len", "sum")
            and len(node.args) == 1
            and not node.keywords
        ):
            v = self.lookup(self.path(node.args[0], expr))
            if v is None:
                return None
            return len(v) if node.func.id == "len" else int(sum(v))
        raise ValueError(f"unsupported expression in {expr!r}: {ast.unparse(node)!r}")

    def solve(
        self, node: ast.expr, value: int, seen: frozenset[str], expr: str
    ) -> tuple[str, int] | None:
        if isinstance(node, ast.Name):
            if (d := self.dim(node.id, seen)) is None:
                return (node.id, value) if self.lookup(node.id) is None else None
            return self.solve(d[1], value, seen | {node.id}, d[0])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return self.solve(node.operand, -value, seen, expr)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
            a, b = self.evaluate(node.left, seen, expr), self.evaluate(node.right, seen, expr)
            add = isinstance(node.op, ast.Add)
            if a is None and b is not None:
                return self.solve(node.left, value - b if add else value + b, seen, expr)
            if b is None and a is not None:
                return self.solve(node.right, value - a if add else a - value, seen, expr)
        return None


def split_bound(element: str) -> tuple[str | None, str]:
    """Split a shape element into its bound operator and the bounded expression."""
    if m := _BOUND_RE.match(element):
        return m.group(), element[m.end() :].strip()
    return None, element


def dim_value(
    expr: str,
    dims: Mapping[str, str] | None = None,
    lookup: Callable[[str], Any] | None = None,
    select: Callable[[str, Any], Any] | None = None,
) -> int | None:
    """Evaluate a dimension or shape expression over input field values."""
    exprs = _DimExprs(dims, lookup)
    if m := _LOCAL_LOOKUP_RE.fullmatch(expr):
        block_name, col_name, fk_field_name = m.groups()
        if select is None:
            raise ValueError(f"{expr!r} is a row-level lookup, which needs select")
        key = exprs.lookup(fk_field_name)
        if key is None:
            return None
        v = select(f"{block_name}.{col_name}", key)
        return None if v is None else int(v)
    return exprs.evaluate(exprs.parse(expr), frozenset(), expr)


def dim_input(
    expr: str,
    dims: Mapping[str, str] | None = None,
    lookup: Callable[[str], Any] | None = None,
    *,
    length: int,
) -> tuple[str, int] | None:
    """Solve for the single unset input dimension in ``expr`` that yields ``length``."""
    if _LOCAL_LOOKUP_RE.fullmatch(expr):
        return None
    exprs = _DimExprs(dims, lookup)
    return exprs.solve(exprs.parse(expr), length, frozenset(), expr)


class BlockHeader(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: InputField
    persistence: PeriodPersistence = "none"
    empty_clears: bool = False

    @model_validator(mode="after")
    def _check_persistence(self) -> BlockHeader:
        if self.persistence != "none" and not isinstance(self.field, Integer):
            raise ValueError(
                f"BlockHeader: persistence={self.persistence!r} requires an Integer field; "
                f"got {type(self.field).__name__}"
            )
        if self.persistence == "none" and self.empty_clears:
            raise ValueError(
                "BlockHeader: empty_clears=True requires carried-forward persistence "
                "(persistence != 'none')"
            )
        return self


def _leads_with_address(item: InputField) -> bool:
    if isinstance(item, Union):
        return all(_leads_with_address(arm) for arm in item.arms.values())
    if not isinstance(item, Record):
        return False
    leading = next(iter(item.fields.values()), None)
    return isinstance(leading, CellID) or (isinstance(leading, Integer) and bool(leading.index))


class Block(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    fields: dict[str, InputField]
    header: BlockHeader | None = None
    write_if_empty: bool = False

    @model_validator(mode="after")
    def _check_persistence_shape(self) -> Block:
        if self.header is None:
            return self
        if self.header.persistence == "per_setting":
            if not self.fields or not all(
                not isinstance(f, List) or _leads_with_address(f.item) for f in self.fields.values()
            ):
                raise ValueError(
                    f"Block {self.name!r}: persistence='per_setting' requires non-list fields "
                    "or list fields whose rows lead with an index integer or cellid"
                )
        elif self.header.persistence == "per_array":
            if not any(isinstance(f, Array) for f in self.fields.values()):
                raise ValueError(
                    f"Block {self.name!r}: persistence='per_array' requires at least one "
                    "Array field"
                )
        return self

    @model_validator(mode="after")
    def _check_field_order(self) -> Block:
        fields_list = list(self.fields.items())
        list_indices = [
            i for i, (_, f) in enumerate(fields_list) if isinstance(f, List) and not f.tagged
        ]
        if len(list_indices) > 1:
            names = [fields_list[i][0] for i in list_indices]
            raise ValueError(
                f"Block {self.name!r}: at most one untagged list field is allowed; found: {names!r}"
            )
        if list_indices and list_indices[0] != len(fields_list) - 1:
            after = [n for n, _ in fields_list[list_indices[0] + 1 :]]
            raise ValueError(
                f"Block {self.name!r}: untagged list field must be last; "
                f"found fields after it: {after!r}"
            )
        return self

    @model_validator(mode="after")
    def _check_list_tags_unique(self) -> Block:
        owners: dict[str, list[str]] = {}
        for name, f in self.fields.items():
            for tag in _leading_tags(f):
                owners.setdefault(tag, []).append(name)
        for name, f in self.fields.items():
            if not (isinstance(f, List) and f.tagged):
                continue
            for tag in f.item_tags:
                if len(owners[tag]) > 1:
                    raise ValueError(
                        f"Block {self.name!r}: tagged list {name!r} item keyword "
                        f"{tag!r} is ambiguous with fields {owners[tag]!r}"
                    )
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        data.pop("name", None)
        if self.header is not None and isinstance(data.get("header"), dict):
            header_data = data["header"]
            if isinstance(header_data.get("field"), dict):
                header_data["field"] = {"name": self.header.field.name, **header_data["field"]}
        return data

    def dump(self, *, strip_names: bool = True, **kwargs: Any) -> dict[str, Any]:
        if strip_names:
            kwargs["context"] = {**(kwargs.get("context") or {}), "strip_names": True}
        return self.model_dump(**kwargs)

    def dump_json(self, *, strip_names: bool = True, **kwargs: Any) -> str:
        if strip_names:
            kwargs["context"] = {**(kwargs.get("context") or {}), "strip_names": True}
        return self.model_dump_json(**kwargs)

    @property
    def optional(self) -> bool:
        return all(f.optional for f in self.fields.values())

    @property
    def repeats(self) -> bool:
        return self.header is not None

    def render(self, *, developmode: bool = False) -> str:
        return _render_block(self, developmode=developmode)

    def get_fields(self, recurse: bool = False) -> OMD:
        items: list[tuple[str, InputField]] = []
        _collect_fields(self.fields, items, recurse=recurse)
        if self.header is not None:
            _collect_fields({self.header.field.name: self.header.field}, items, recurse=recurse)
        return OMD(items)


ObservationField = Annotated[
    Integer | Double | String | CellID | Array | Record | Union,
    PydanticField(discriminator="type"),
]


class ComponentBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str | None = CURRENT_SPEC_VERSION
    name: str
    parent: str | list[str] | None = None
    ftype: str | None = None
    developmode: bool = False
    dims: dict[str, InputDim] | None = None
    runtime_dims: dict[str, RuntimeDim] | None = None
    roles: dict[str, RoleImplementationT] | None = None
    blocks: dict[str, Block] | None = None
    observations: dict[str, ObservationField] | None = None
    memory: dict[str, MemoryVariable] | None = None

    @field_validator("runtime_dims")
    @classmethod
    def _check_runtime_dim_names(
        cls, v: dict[str, RuntimeDim] | None
    ) -> dict[str, RuntimeDim] | None:
        for dim_name in v or {}:
            if not _DIM_RE.fullmatch(dim_name):
                raise ValueError(f"Runtime dimension name {dim_name!r} must be an identifier")
        return v

    @field_validator("memory")
    @classmethod
    def _check_memory_names(
        cls, v: dict[str, MemoryVariable] | None
    ) -> dict[str, MemoryVariable] | None:
        for var_name in v or {}:
            if not _IDENT_RE.fullmatch(var_name):
                raise ValueError(f"Memory variable name {var_name!r} must be an identifier")
        return v

    @model_validator(mode="after")
    def _check_option_field_placement(self) -> ComponentBase:
        def _reject_option_attrs(field: InputField, location: str) -> None:
            if field.label is not None or field.affects_values or field.notes is not None:
                raise ValueError(
                    f"{self.name}: {location} field {field.name!r}: option classification "
                    "attributes (label, affects_values, notes) are only valid on top-level "
                    "fields of the 'options' block"
                )

        for bname, block in (self.blocks or {}).items():
            if block.header is not None:
                for f in iter_subfields(block.header.field):
                    _reject_option_attrs(f, f"block {bname!r} header")
            for field in block.fields.values():
                if bname == "options":
                    for sub in list(iter_subfields(field))[1:]:
                        _reject_option_attrs(sub, "nested options")
                else:
                    for sub in iter_subfields(field):
                        _reject_option_attrs(sub, f"block {bname!r}")
        for obs_name, obs_field in (self.observations or {}).items():
            for sub in iter_subfields(obs_field):
                _reject_option_attrs(sub, f"observation {obs_name!r}")
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        if "type" not in data:
            data = {"type": getattr(self, "type"), **data}
        return data

    def dump(self, *, strip_names: bool = True, **kwargs: Any) -> dict[str, Any]:
        if strip_names:
            kwargs["context"] = {**(kwargs.get("context") or {}), "strip_names": True}
        return self.model_dump(**kwargs)

    def dump_json(self, *, strip_names: bool = True, **kwargs: Any) -> str:
        if strip_names:
            kwargs["context"] = {**(kwargs.get("context") or {}), "strip_names": True}
        return self.model_dump_json(**kwargs)

    def dump_toml(self, *, schema_version: str | None = None) -> str:
        raw = self.dump(exclude_defaults=True, exclude_none=True)
        sv = self.schema_version if schema_version is None else schema_version
        ordered: dict[str, Any] = {}
        for key in (
            "type",
            "schema_version",
            "name",
            "parent",
            "ftype",
            "multi",
            "subtype",
            "developmode",
            "dependent_variable",
            "solution",
            "discretizations",
            "variant",
            "dims",
            "runtime_dims",
            "roles",
            "blocks",
            "observations",
            "memory",
        ):
            if key == "schema_version":
                raw.pop("schema_version", None)
                if sv is not None:
                    ordered["schema_version"] = sv
            elif key in raw:
                ordered[key] = raw.pop(key)
        ordered.update(raw)
        return tomli_w.dumps(to_toml_safe(ordered))

    def get_fields(self, recurse: bool = False) -> OMD:
        items: list[tuple[str, InputField]] = []
        for block in (self.blocks or {}).values():
            items.extend(block.get_fields(recurse=recurse).items(multi=True))
        return OMD(items)

    def get_block(self, field_name: str) -> Block | None:
        for block in (self.blocks or {}).values():
            if block.fields.get(field_name) is not None or (
                block.header is not None and block.header.field.name == field_name
            ):
                return block
        return None

    def render(self, *, developmode: bool = False) -> str:
        return "\n\n".join(
            _render_block(b, developmode=developmode) for b in (self.blocks or {}).values()
        )


class Simulation(ComponentBase):
    type: Literal["simulation"] = "simulation"


class Model(ComponentBase):
    type: Literal["model"] = "model"
    dependent_variable: str | None = None
    solution: str | None = None
    discretizations: list[str] = PydanticField(default_factory=list)


class Package(ComponentBase):
    type: Literal["package"] = "package"
    multi: bool = False
    subtype: Literal["solution", "exchange", "stress", "advanced", "utility"] | None = None
    variant: Variant | None = None


Component = Annotated[
    Simulation | Model | Package,
    PydanticField(discriminator="type"),
]


@dataclass(frozen=True)
class _ShapeRef:
    kind: Literal["dim", "sibling", "lookup"]
    name: str
    offset: int = 0
    bound: str | None = None
    block: str | None = None
    fk_field: str | None = None


def _parse_shape_element(element: str, record: Record | None = None) -> _ShapeRef:
    bound, core = split_bound(element)
    if bound is not None and split_bound(core)[0] is not None:
        raise ValueError(
            f"invalid shape element {element!r}: at most one bound operator is allowed"
        )
    if m := _LOCAL_LOOKUP_RE.fullmatch(core):
        block_name, col_name, fk_field_name = m.groups()
        return _ShapeRef("lookup", col_name, bound=bound, block=block_name, fk_field=fk_field_name)
    if _DIM_RE.fullmatch(core):
        name, offset = core, 0
    elif m := _ARITH_RE.fullmatch(core):
        name, sign, n = m.groups()
        offset = int(sign + n)
    else:
        raise ValueError(f"invalid shape element {element!r}: {_SHAPE_FORMS}")
    sibling = record is not None and isinstance(record.fields.get(name), Integer)
    return _ShapeRef("sibling" if sibling else "dim", name, offset=offset, bound=bound)


def _find_list_in_block(component: ComponentBase, block_name: str) -> List | None:
    block = (component.blocks or {}).get(block_name)
    if block is None:
        return None
    for f in block.fields.values():
        if isinstance(f, List):
            return f
    return None


def _check_shape_element(
    element: str,
    field: Array | List,
    known_dims: set[str],
    component: ComponentBase | None = None,
    enclosing_record: Record | None = None,
) -> None:
    try:
        ref = _parse_shape_element(element, enclosing_record)
        _check_shape_ref(element, ref, known_dims, component, enclosing_record)
        if ref.kind != "dim" and list(enclosing_record.fields)[-1] != field.name:  # type: ignore[union-attr]
            raise ValueError(
                f"invalid shape element {element!r}: it varies by row, so "
                f"{field.name!r} must be the rightmost field in its record"
            )
    except ValueError as e:
        raise ValueError(f"{type(field).__name__} {field.name!r} has {e}") from None


def _check_shape_ref(
    element: str,
    ref: _ShapeRef,
    known_dims: set[str],
    component: ComponentBase | None,
    enclosing_record: Record | None,
) -> None:
    where = f"invalid shape element {element!r}"
    if ref.kind == "dim":
        if ref.name not in known_dims:
            raise ValueError(f"{where}: {ref.name!r} does not resolve to a known input dim")
        return
    if ref.kind == "sibling":
        if ref.name in known_dims:
            raise ValueError(f"{where}: {ref.name!r} is both a dim and a sibling field")
        return
    if enclosing_record is None or component is None:
        raise ValueError(f"{where}: a row-level lookup requires an enclosing record")
    assert ref.block is not None and ref.fk_field is not None
    list_field = _find_list_in_block(component, ref.block)
    if list_field is None:
        raise ValueError(f"{where}: {ref.block!r} is not a list block in this component")
    item = list_field.item
    item_fields: Mapping[str, InputField] = item.fields if isinstance(item, Record) else item.arms
    col_field = item_fields.get(ref.name)
    if col_field is None:
        raise ValueError(f"{where}: {ref.name!r} is not a field in {list_field.name!r} item")
    if not isinstance(col_field, Integer):
        raise ValueError(f"{where}: {ref.name!r} is {type(col_field).__name__}, must be Integer")
    fk_field = enclosing_record.fields.get(ref.fk_field)
    if fk_field is None:
        raise ValueError(
            f"{where}: {ref.fk_field!r} is not a sibling field in the enclosing record"
        )
    fk: ForeignKey | None = getattr(fk_field, "fk", None)
    if fk is None or fk.block != ref.block:
        raise ValueError(
            f"{where}: {ref.fk_field!r}.fk does not reference local block {ref.block!r}"
        )


def _key_scopes(field: InputField) -> set[str]:
    keys = (getattr(field, "pk", None), getattr(field, "fk", None))
    return {k.scope for k in keys if k is not None and k.scope is not None}


def _check_record_keys(
    fields: Mapping[str, InputField], outer: Mapping[str, InputField] | None = None
) -> None:
    pks = [n for n, f in fields.items() if getattr(f, "pk", None) is not None]
    if len(pks) > 1:
        raise ValueError(f"Fields {pks!r}: a row may have only one pk")
    visible = {**(outer or {}), **fields}
    for name, field in fields.items():
        scopes = _key_scopes(field)
        if len(scopes) > 1:
            raise ValueError(f"Field {name!r}: pk and fk scopes differ, {sorted(scopes)!r}")
        for scope in scopes:
            if scope == name or not isinstance(visible.get(scope), String | Integer):
                raise ValueError(
                    f"Field {name!r} scope={scope!r}: not another String or Integer "
                    "field in the same or an enclosing record"
                )
    for name in fields:
        chain = [name]
        while scopes := _key_scopes(visible[chain[-1]]):
            (scope,) = scopes
            if scope in chain:
                raise ValueError(f"Fields {chain!r}: scopes form a cycle")
            chain.append(scope)


def _validate_local_fks(component: ComponentBase, spec: Spec) -> None:
    def _check_fk(field: InputField, fk: ForeignKey, visible: Mapping[str, InputField]) -> None:
        if fk.bound is not None:
            where = f"{component.name}: Field {field.name!r} fk bound={fk.bound!r}"
            if not (isinstance(field, Integer) and field.index is True):
                raise ValueError(f"{where}: a '<=dim' fk needs an integer index column")
            if fk.bound not in spec.input_dims(component.name):
                raise ValueError(f"{where}: names no visible input dim of {component.name}")
            return
        assert fk.path is not None and fk.block is not None and fk.field is not None
        where = f"{component.name}: Field {field.name!r} fk={fk.path!r}"
        is_string = isinstance(field, String) or (
            isinstance(field, Array) and field.dtype == "string"
        )
        if is_string:
            target_block = (component.blocks or {}).get(fk.block)
            target_field = target_block.fields.get(fk.field) if target_block else None
            if isinstance(target_field, Array) and target_field.dtype == "string":
                return
        list_field = _find_list_in_block(component, fk.block)
        if list_field is None:
            raise ValueError(f"{where}: {fk.block!r} is not a list block in {component.name}")
        item = list_field.item
        item_fields: Mapping[str, InputField] = (
            item.fields if isinstance(item, Record) else item.arms
        )
        target_pk: PrimaryKey | None = getattr(item_fields.get(fk.field), "pk", None)
        if target_pk is None:
            raise ValueError(f"{where}: {fk.field!r} is not the pk of list {list_field.name!r}")
        if (fk.scope is None) != (target_pk.scope is None):
            raise ValueError(
                f"{where}: scope={fk.scope!r}, but the target pk's is "
                f"{target_pk.scope!r}; both or neither must be scoped"
            )
        if fk.scope is not None and target_pk.scope is not None:
            ours = getattr(visible[fk.scope], "fk", None)
            theirs = getattr(item_fields[target_pk.scope], "fk", None)
            if ours is not None and theirs is not None and ours != theirs:
                raise ValueError(
                    f"{where}: scope {fk.scope!r} references {ours.path!r}, but the "
                    f"target's scope {target_pk.scope!r} references {theirs.path!r}"
                )

    def _walk(
        fields: Mapping[str, InputField],
        *,
        record: bool = False,
        outer: Mapping[str, InputField] | None = None,
    ) -> None:
        if record:
            _check_record_keys(fields, outer)
        visible = {**(outer or {}), **fields}
        inner = visible if record else outer
        for field in fields.values():
            fk: ForeignKey | None = getattr(field, "fk", None)
            if fk is not None:
                _check_fk(field, fk, visible)
            if isinstance(field, Record):
                _walk(field.fields, record=True, outer=inner)
            elif isinstance(field, Union):
                _walk(field.arms, outer=inner)
            elif isinstance(field, List):
                item = field.item
                forms = [item] if isinstance(item, Record) else list(item.arms.values())
                for form in forms:
                    if isinstance(form, Record):
                        _walk(form.fields, record=True)
                    else:
                        _walk({form.name: form})

    for block in (component.blocks or {}).values():
        _walk(block.fields)
    if component.observations:
        _walk(cast("Mapping[str, InputField]", component.observations), record=True)


def iter_files_with_context(
    fields: Mapping[str, InputField],
    *,
    record_siblings: Mapping[str, InputField] | None = None,
) -> Iterator[tuple[File, Mapping[str, InputField], Mapping[str, InputField]]]:
    for field in fields.values():
        match field:
            case File():
                yield field, fields, record_siblings or {}
            case Record():
                merged = {**(record_siblings or {}), **field.fields}
                yield from iter_files_with_context(field.fields, record_siblings=merged)
            case Union():
                yield from iter_files_with_context(field.arms, record_siblings=record_siblings)
            case List():
                item = field.item
                if isinstance(item, Record):
                    yield from iter_files_with_context(item.fields, record_siblings=item.fields)
                else:
                    yield from iter_files_with_context(item.arms, record_siblings=None)


def _validate_file_links(component: ComponentBase, spec: Spec) -> None:
    for block in (component.blocks or {}).values():
        for file_field, direct_siblings, record_siblings in iter_files_with_context(block.fields):
            if (
                file_field.component is None
                and file_field.component_ftype is None
                and file_field.hosts is None
            ):
                continue
            where = f"{component.name}: File {file_field.name!r}"
            if file_field.direction != "in":
                raise ValueError(f"{where}: only an input file may link a component")
            if file_field.component is None:
                raise ValueError(f"{where}: component_ftype without component")
            targets = [
                n
                for n, c in spec.children(component.name).items()
                if admits(file_field.component, c)
            ]
            if not targets:
                raise ValueError(
                    f"{where}: component={file_field.component!r} matches none of this "
                    "component's children"
                )
            if file_field.component_ftype is None:
                families = {spec.components[n].ftype or n for n in targets}
                if len(families) > 1:
                    raise ValueError(
                        f"{where}: component={file_field.component!r} matches several "
                        f"components {sorted(targets)} and has no component_ftype"
                    )
            elif not isinstance(direct_siblings.get(file_field.component_ftype), String):
                raise ValueError(
                    f"{where}: component_ftype={file_field.component_ftype!r} is not a sibling "
                    "String field in the same record"
                )
            if file_field.hosts is not None:
                for child_attr, sibling_name in file_field.hosts.items():
                    if sibling_name not in record_siblings:
                        raise ValueError(
                            f"{where}: hosts maps {child_attr!r} to unknown sibling "
                            f"{sibling_name!r} in enclosing record"
                        )


def _is_cellid(field: InputField) -> bool:
    return isinstance(field, CellID) or (isinstance(field, Array) and field.dtype == "cellid")


def _validate_cellid_fields(component: ComponentBase, spec: Spec) -> None:
    is_exchange = getattr(component, "subtype", None) == "exchange"
    has_exchange_parent = any(
        getattr(spec.components.get(p), "subtype", None) == "exchange"
        for p in _parents_as_set(component.parent)
    )
    two_model = is_exchange or has_exchange_parent

    def _cellids(field: InputField, in_item: bool) -> list[list[CellID | Array]]:
        if _is_cellid(field):
            assert isinstance(field, (CellID, Array))
            if not in_item:
                raise ValueError(
                    f"{component.name}: {type(field).__name__} {field.name!r}: "
                    "a cellid is only valid as a column in a list item"
                )
            if is_exchange and field.model is None:
                raise ValueError(
                    f"{component.name}: {type(field).__name__} {field.name!r}: "
                    "an exchange's cellid must specify model='model1' or 'model2'"
                )
            if not two_model and field.model is not None:
                raise ValueError(
                    f"{component.name}: {type(field).__name__} {field.name!r}: "
                    f"model={field.model!r} is only valid on exchanges or exchange subpackages"
                )
            return [[field]]
        if isinstance(field, List):
            _check_item(field.item)
        elif isinstance(field, Record):
            rows: list[list[CellID | Array]] = [[]]
            for subfield in field.fields.values():
                rows = [row + alt for row in rows for alt in _cellids(subfield, in_item)]
            return rows
        elif isinstance(field, Union):
            return [alt for arm in field.arms.values() for alt in _cellids(arm, in_item)]
        return [[]]

    def _check_item(item: InputField) -> None:
        for cellids in _cellids(item, True):
            if len({c.model is None for c in cellids}) > 1:
                names = {c.name: c.model for c in cellids}
                raise ValueError(
                    f"{component.name}: Cellid columns {names!r} mix model=None with "
                    "'model1'/'model2'"
                )

    for block in (component.blocks or {}).values():
        for field in block.fields.values():
            _cellids(field, False)
    for obs_field in (component.observations or {}).values():
        _check_item(obs_field)


def iter_subfields(field: InputField) -> Iterator[InputField]:
    yield field
    for child in getattr(field, "children", {}).values():
        yield from iter_subfields(child)


def _validate_when_fields(component: ComponentBase) -> None:
    options = (component.blocks or {}).get("options")
    keywords = {n for n, f in (options.fields if options else {}).items() if isinstance(f, Keyword)}
    fields = [f for block in (component.blocks or {}).values() for f in block.fields.values()]
    for field in [*fields, *(component.observations or {}).values()]:
        for f in iter_subfields(field):
            if f.when is not None and f.when not in keywords:
                raise ValueError(
                    f"{component.name}: {f.name!r}: when={f.when!r} names no local keyword option"
                )


def _obs_columns(field: InputField) -> list[int]:
    if isinstance(field, Union):
        return [n for arm in field.arms.values() for n in _obs_columns(arm)]
    return [len(field.fields) if isinstance(field, Record) else 1]


def _validate_observations(component: ComponentBase) -> None:
    for obstype, field in (component.observations or {}).items():
        where = f"{component.name}: Observation {obstype!r}"
        if obstype != obstype.lower():
            raise ValueError(f"{where}: name must be lower case")
        tagged = [f.name for f in iter_subfields(field) if f.tagged]
        if tagged:
            raise ValueError(f"{where}: {tagged} must be untagged")
        if any(n not in (1, 2) for n in _obs_columns(field)):
            raise ValueError(f"{where}: each form must fill id and at most id2")


def _validate_developmode(model: Model, spec: Spec) -> None:
    if not model.developmode:
        return
    models = [c for c in spec.components.values() if isinstance(c, Model)]
    for name, c in spec.components.items():
        if not isinstance(c, Package) or c.developmode:
            continue
        if c.subtype == "exchange":
            covered = model.ftype in (c.ftype or "").split("-")
        else:
            covered = admits(c.parent, model) and all(
                m.developmode for m in models if admits(c.parent, m)
            )
        if covered:
            raise ValueError(f"{name}: must be developmode, because {model.name} is")


def _validate_array_shapes(component: ComponentBase, spec: Spec) -> None:
    if not component.blocks:
        return
    known_dims = spec.input_dims(component.name)

    def _check_array(arr: Array, enclosing: Record | None) -> None:
        if not arr.shape:
            if enclosing is not None:
                fields_list = list(enclosing.fields.keys())
                if not fields_list or fields_list[-1] != arr.name:
                    raise ValueError(
                        f"{component.name}: Array {arr.name!r}: only the rightmost field in a "
                        "record may have an undeclared shape (self-sizing)"
                    )
            return
        for elem in arr.shape:
            _check_shape_element(elem, arr, known_dims, component, enclosing)

    for block in component.blocks.values():
        for field in block.fields.values():
            if isinstance(field, Array):
                _check_array(field, None)
            elif isinstance(field, Record):
                for subfield in field.fields.values():
                    if isinstance(subfield, Array):
                        _check_array(subfield, field)
            elif isinstance(field, List):
                for elem in field.shape:
                    _check_shape_element(elem, field, known_dims)
                if isinstance(field.item, Record):
                    for subfield in field.item.fields.values():
                        if isinstance(subfield, Array):
                            _check_array(subfield, field.item)


def _inject_field_names(fields: dict[str, Any]) -> None:
    for field_name, field in fields.items():
        field.setdefault("name", field_name)
        _inject_field_names(field.get("fields") or {})
        _inject_field_names(field.get("arms") or {})
        item = field.get("item")
        if isinstance(item, dict):
            item.setdefault("name", field_name)
            _inject_field_names(item.get("fields") or {})
            _inject_field_names(item.get("arms") or {})


def _inject_names(comp_data: dict[str, Any]) -> None:
    _inject_field_names(comp_data.get("observations") or {})
    for block_name, block in (comp_data.get("blocks") or {}).items():
        block.setdefault("name", block_name)
        _inject_field_names(block.get("fields") or {})
        header = block.get("header")
        if isinstance(header, dict):
            header_field = header.get("field")
            if isinstance(header_field, dict):
                _inject_field_names(header_field.get("fields") or {})
                _inject_field_names(header_field.get("arms") or {})


def _field_option(component: ComponentBase, option_name: str) -> Option | None:
    opt_block = (component.blocks or {}).get("options")
    if opt_block is None:
        return None
    field = opt_block.fields.get(option_name)
    if field is None or field.label is None:
        return None
    return Option(label=field.label, affects_values=field.affects_values, notes=field.notes)


class Spec(BaseModel):
    """Complete MODFLOW 6 specification: shared metadata plus per-component specs."""

    model_config = ConfigDict(extra="forbid")

    common: Common = PydanticField(default_factory=Common)
    components: dict[str, Component] = PydanticField(default_factory=dict)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def schema_version(self) -> str:
        return self.common.schema_version

    @property
    def root(self) -> Simulation | None:
        for c in self.components.values():
            if isinstance(c, Simulation):
                return c
        return None

    @property
    def models(self) -> dict[str, Model]:
        return {n: c for n, c in self.components.items() if isinstance(c, Model)}

    @property
    def variants(self) -> dict[str, Variant]:
        return {
            n: c.variant
            for n, c in self.components.items()
            if isinstance(c, Package) and c.variant is not None
        }

    def children(self, name: str) -> dict[str, Component]:
        component = self.components[name]
        return {
            n: c for n, c in self.components.items() if n != name and admits(c.parent, component)
        }

    def ftype_family(self, token: str, context: str) -> list[str]:
        """Child component names under ``context`` sharing file type ``token``."""
        token = token.upper()
        return sorted(n for n, c in self.children(context).items() if c.ftype == token)

    def base_component(self, component_name: str) -> str | None:
        comp = self.components.get(component_name)
        if isinstance(comp, Package) and comp.variant is not None:
            return comp.variant.base
        return None

    def variant_family(self, component_name: str) -> set[str]:
        """Return ``component_name`` with its base and sibling variant components."""
        base = self.base_component(component_name) or component_name
        family = {base}
        for cname, comp in self.components.items():
            if isinstance(comp, Package) and comp.variant is not None and comp.variant.base == base:
                family.add(cname)
        return family

    def option(self, component_name: str, option_name: str) -> Option | None:
        """Resolve an option's classification: component, variant base, then common."""
        comp = self.components.get(component_name)
        if comp is not None:
            opt = _field_option(comp, option_name)
            if opt is not None:
                return opt
        base_name = self.base_component(component_name)
        if base_name is not None:
            base = self.components.get(base_name)
            if base is not None:
                opt = _field_option(base, option_name)
                if opt is not None:
                    return opt
        return self.common.options.get(option_name)

    def classify_option(self, component_name: str, option_name: str) -> Option:
        spec = self.option(component_name, option_name)
        if spec is None:
            raise KeyError(
                f"Option {option_name!r} on component {component_name!r} is not classified"
            )
        return spec

    def roles_for(self, component_name: str) -> dict[str, RoleImplementation]:
        comp = self.components.get(component_name)
        if comp is None or not comp.roles:
            return {}
        return dict(comp.roles)

    def implementations_of(self, role_name: str) -> dict[str, RoleImplementation]:
        return {
            cname: comp.roles[role_name]
            for cname, comp in self.components.items()
            if comp.roles and role_name in comp.roles
        }

    def _parents_in_models(self, parent: str | list[str] | None) -> set[str]:
        result: set[str] = set()
        todo = list(_parents_as_set(parent))
        while todo:
            p = todo.pop()
            if p in result:
                continue
            result.add(p)
            c = self.components.get(p)
            if isinstance(c, Package):
                todo.extend(_parents_as_set(c.parent))
        return result

    def local_dims(self, component_name: str) -> set[str]:
        return set((self.components[component_name].dims or {}).keys())

    def dim_visible_to(
        self,
        provider_name: str,
        requester_name: str,
        scope: DimScope,
    ) -> bool:
        """Whether a dim with ``scope`` on ``provider_name`` reaches ``requester_name``."""
        if provider_name == requester_name:
            return True
        if scope == "simulation":
            return True
        requester = self.components[requester_name]
        if scope == "component":
            return provider_name in _parents_as_set(requester.parent)
        provider = self.components[provider_name]
        req_model_parents = list(self._parents_in_models(requester.parent))
        return _receives_from(req_model_parents, provider.parent, requester_name=requester_name)

    def input_dims(self, component_name: str) -> set[str]:
        component = self.components[component_name]
        visible = set((component.dims or {}).keys())
        for cname, c in self.components.items():
            if cname == component_name:
                continue
            for dim_name, dim in (c.dims or {}).items():
                if self.dim_visible_to(cname, component_name, dim.scope):
                    visible.add(dim_name)
        return visible

    def local_runtime_dims(self, component_name: str) -> set[str]:
        comp = self.components.get(component_name)
        if comp is None or not comp.runtime_dims:
            return set()
        return set(comp.runtime_dims.keys())

    def runtime_dims_for(self, component_name: str) -> set[str]:
        visible = self.local_runtime_dims(component_name)
        if component_name not in self.components:
            return visible
        for cname, comp in self.components.items():
            if cname == component_name or not comp.runtime_dims:
                continue
            for dim_name, dim in comp.runtime_dims.items():
                if self.dim_visible_to(cname, component_name, dim.scope):
                    visible.add(dim_name)
        return visible

    def all_dims_for(self, component_name: str) -> set[str]:
        input_dims = self.input_dims(component_name) if component_name in self.components else set()
        return input_dims | self.runtime_dims_for(component_name)

    def settable_variables(self, component_name: str) -> dict[str, MemoryVariable]:
        comp = self.components.get(component_name)
        if comp is None or not comp.memory:
            return {}
        return {k: v for k, v in comp.memory.items() if v.settable}

    def encoded_variables(self, component_name: str) -> dict[str, list[str]]:
        comp = self.components.get(component_name)
        if comp is None or not comp.memory:
            return {}
        return {k: list(v.encoding_flags) for k, v in comp.memory.items() if v.encoding_flags}

    @model_validator(mode="after")
    def _validate_collection(self) -> Spec:
        versions = {self.common.schema_version}
        for key, comp in self.components.items():
            if key != comp.name:
                raise ValueError(
                    f"Spec component key {key!r} does not match component name {comp.name!r}"
                )
            if comp.schema_version is not None:
                versions.add(comp.schema_version)
        if len(versions) > 1:
            raise ValueError(
                "All components and common.toml must share the same schema_version; "
                f"found: {sorted(versions)}"
            )
        return self

    @model_validator(mode="after")
    def _validate_relations(self) -> Spec:
        for name, component in self.components.items():
            if component.dims:
                _resolve_derived_dims(component, self.input_dims(name))
        for component in self.components.values():
            _validate_local_fks(component, self)
            _validate_file_links(component, self)
            _validate_cellid_fields(component, self)
            _validate_when_fields(component)
            _validate_observations(component)
            _validate_array_shapes(component, self)
        for component in self.components.values():
            if isinstance(component, Model):
                _validate_developmode(component, self)
        return self

    def dump_dir(self, path: str | PathLike[str]) -> list[Path]:
        out_dir = Path(path).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        common_path = out_dir / "common.toml"
        common_path.write_text(self.common.dump_toml(), encoding="utf-8")
        written.append(common_path)
        for name, comp in sorted(self.components.items()):
            out_path = out_dir / f"{name}.toml"
            out_path.write_text(
                comp.dump_toml(schema_version=comp.schema_version or self.schema_version),
                encoding="utf-8",
            )
            written.append(out_path)
        return written

    @classmethod
    def load(
        cls,
        path: str | PathLike[str],
        *,
        common_path: str | PathLike[str] | None = None,
    ) -> Spec:
        src = Path(path).expanduser().resolve()
        if not src.is_dir():
            raise FileNotFoundError(f"Spec directory does not exist: {src}")

        if common_path is not None:
            common = Common.load(common_path)
        elif (src / "common.toml").is_file():
            common = Common.load(src / "common.toml")
        elif (src / "common.json").is_file():
            common = Common.load(src / "common.json")
        else:
            common = load_common()

        toml_paths = sorted(p for p in src.glob("*.toml") if p.stem != "common")
        json_paths = sorted(
            p for p in src.glob("*.json") if p.name not in _SCHEMA_JSON_NAMES and p.stem != "common"
        )
        components: dict[str, Any] = {}
        if toml_paths:
            for p in toml_paths:
                with p.open("rb") as f:
                    data = tomli.load(f)
                _inject_names(data)
                components[data["name"]] = data
        elif json_paths:
            for p in json_paths:
                with p.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                _inject_names(data)
                components[data["name"]] = data
        return cls(common=common, components=components)


def component_json_schema() -> dict[str, Any]:
    schema = TypeAdapter(Component).json_schema()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": (
            "https://raw.githubusercontent.com/MODFLOW-ORG/modflow-devtools/main/"
            "modflow_devtools/spec/schema.json"
        ),
        "title": "MODFLOW 6 component specification",
        "description": (
            "Unified per-component schema for MODFLOW 6 (logical, input-file, and runtime memory)."
        ),
        **schema,
    }


def common_json_schema() -> dict[str, Any]:
    schema = TypeAdapter(Common).json_schema()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": (
            "https://raw.githubusercontent.com/MODFLOW-ORG/modflow-devtools/main/"
            "modflow_devtools/spec/common.schema.json"
        ),
        "title": "MODFLOW 6 shared specification",
        "description": "Corpus-level shared roles and common option classifications.",
        **schema,
    }
