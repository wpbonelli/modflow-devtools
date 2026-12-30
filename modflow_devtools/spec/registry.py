"""Registries for loading MODFLOW 6 specifications from local or remote sources."""

from __future__ import annotations

import json
import os
import warnings
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import tomli
from pydantic import BaseModel, ConfigDict, PrivateAttr

from modflow_devtools.spec.convert import convert_dfns
from modflow_devtools.spec.schema import Common, Spec, load_common

if TYPE_CHECKING:
    from modflow_devtools.dfns.registry import RemoteDfnRegistry
    from modflow_devtools.dfns.schema import Dfns as LegacyDfns

_EXCLUDED_STEMS = frozenset({"common", "flopy", "schema", "common.schema"})

_DirKind = Literal["spec", "legacy_dfn"]


def _import_dfns_registry() -> type[RemoteDfnRegistry]:
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r".*modflow_devtools\.dfns.*experimental.*",
            category=FutureWarning,
        )
        from modflow_devtools.dfns.registry import RemoteDfnRegistry

    return RemoteDfnRegistry


def _load_legacy_dfns(path: Path) -> LegacyDfns:
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r".*modflow_devtools\.dfns.*experimental.*",
            category=FutureWarning,
        )
        from modflow_devtools.dfns.schema import Dfns

    return Dfns.load(path)


def _auto_sync() -> bool:
    return os.environ.get("MODFLOW_DEVTOOLS_AUTO_SYNC", "").lower() in ("1", "true", "yes")


def _inspect_dir(root: Path) -> _DirKind:
    if not root.is_dir():
        raise FileNotFoundError(f"Spec directory does not exist: {root}")

    dfn_files = [p for p in sorted(root.glob("*.dfn")) if p.stem not in _EXCLUDED_STEMS]
    if dfn_files:
        return "legacy_dfn"

    toml_files = [p for p in sorted(root.glob("*.toml")) if p.stem not in _EXCLUDED_STEMS]
    json_files = [p for p in sorted(root.glob("*.json")) if p.stem not in _EXCLUDED_STEMS]

    sample = toml_files[0] if toml_files else (json_files[0] if json_files else None)
    if sample is not None:
        if sample.suffix == ".toml":
            with sample.open("rb") as f:
                data = tomli.load(f)
        else:
            with sample.open(encoding="utf-8") as f:
                data = json.load(f)
        sv = data.get("schema_version")
        if isinstance(sv, str) and sv.startswith("2."):
            return "legacy_dfn"
        if "type" in data and "name" in data:
            return "spec"
        raise ValueError(f"Unrecognized spec file format in {root}: {sample.name}")

    yaml_files = [
        p
        for ext in ("*.yaml", "*.yml")
        for p in sorted(root.glob(ext))
        if p.stem not in _EXCLUDED_STEMS
    ]
    if yaml_files:
        return "legacy_dfn"

    raise FileNotFoundError(f"No spec files found in {root}")


def _resolve_common_in_dir(root: Path | None, override: Path | None) -> Common:
    if override is not None:
        return Common.load(override)
    if root is not None:
        for fname in ("common.toml", "common.json"):
            candidate = root / fname
            if candidate.is_file():
                return Common.load(candidate)
    return load_common()


def _load_spec_from_dir(root: Path, common_override: Path | None) -> Spec:
    kind = _inspect_dir(root)
    if kind == "spec":
        return Spec.load(root, common_path=common_override)
    common = _resolve_common_in_dir(root, common_override)
    return convert_dfns(_load_legacy_dfns(root), common=common)


class SpecRegistry(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    common_path: Path | None = None

    def model_post_init(self, _context: Any) -> None:
        if self.common_path is not None:
            object.__setattr__(self, "common_path", self.common_path.expanduser().resolve())

    def common(self) -> Common:
        return _resolve_common_in_dir(None, self.common_path)

    def spec(self) -> Spec:
        raise NotImplementedError


class LocalSpecRegistry(SpecRegistry):
    """Registry backed by a local spec directory (native specs or legacy DFNs)."""

    path: Path

    def model_post_init(self, _context: Any) -> None:
        super().model_post_init(_context)
        object.__setattr__(self, "path", self.path.expanduser().resolve())

    def common(self) -> Common:
        return _resolve_common_in_dir(self.path, self.common_path)

    def spec(self) -> Spec:
        return _load_spec_from_dir(self.path, self.common_path)


class RemoteSpecRegistry(SpecRegistry):
    """Registry backed by a GitHub release."""

    release_id: str
    _dfn: Any = PrivateAttr(default=None)

    def _dfn_registry(self) -> RemoteDfnRegistry:
        if self._dfn is None:
            cls = _import_dfns_registry()
            self._dfn = cls(release_id=self.release_id)
        return self._dfn

    def _cached_dir(self) -> Path | None:
        reg = self._dfn_registry()
        repo, tag = self.release_id.split("@")
        if tag == "latest" and reg._latest is not None:
            candidate = reg.base_cache_path() / repo / reg._latest
            if candidate.is_dir() and any(candidate.iterdir()):
                return candidate
        cached = reg.cached_tag()
        if cached is not None:
            return reg.base_cache_path() / repo / cached
        return None

    def _resolve_cache_dir(self) -> Path:
        cached = self._cached_dir()
        if cached is not None:
            return cached
        self.sync()
        return self._dfn_registry().cache_path

    @property
    def cache_path(self) -> Path:
        return self._dfn_registry().cache_path

    def latest_tag(self) -> str:
        """Resolve the release tag, querying GitHub for ``@latest``."""
        return self._dfn_registry().latest_tag()

    def cached_tag(self) -> str | None:
        """Return the cached release tag without network access."""
        return self._dfn_registry().cached_tag()

    def sync(self, force: bool = False) -> None:
        self._dfn_registry().sync(force=force)

    def common(self) -> Common:
        """Load shared common metadata without triggering a network request."""
        return _resolve_common_in_dir(self._cached_dir(), self.common_path)

    def spec(self) -> Spec:
        return _load_spec_from_dir(self._resolve_cache_dir(), self.common_path)

    @classmethod
    def from_ids(
        cls,
        *ids: str,
        common_path: str | PathLike[str] | None = None,
    ) -> dict[str, RemoteSpecRegistry]:
        cp = Path(common_path) if common_path is not None else None
        registries: dict[str, RemoteSpecRegistry] = {}
        for release_id in ids:
            registry = cls(release_id=release_id, common_path=cp)
            if _auto_sync() and registry.cached_tag() is None:
                registry.sync()
            registries[release_id] = registry
        return registries

    @classmethod
    def load(
        cls,
        path: str | PathLike[str],
        common_path: str | PathLike[str] | None = None,
    ) -> dict[str, RemoteSpecRegistry]:
        dfn_cls = _import_dfns_registry()
        cp = Path(common_path) if common_path is not None else None
        return {rid: cls(release_id=rid, common_path=cp) for rid in dfn_cls.load(path)}

    @classmethod
    def load_default(
        cls,
        common_path: str | PathLike[str] | None = None,
    ) -> dict[str, RemoteSpecRegistry]:
        dfn_cls = _import_dfns_registry()
        cp = Path(common_path) if common_path is not None else None
        return {rid: cls(release_id=rid, common_path=cp) for rid in dfn_cls.load_default()}


__all__ = [
    "LocalSpecRegistry",
    "RemoteSpecRegistry",
    "SpecRegistry",
]
