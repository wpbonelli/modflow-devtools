"""Registries for loading MODFLOW 6 specifications from local or remote sources.

Supports both native split specification directories (``mf6_files/``,
``mf6_memory/``, and optional ``logical/``) and legacy ``modflow_devtools.dfns``
corpora, converting legacy DFNs on load so downstream consumers only depend on
``modflow_devtools.spec``.
"""

from __future__ import annotations

import json
import os
import warnings
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import tomli
from pydantic import BaseModel, ConfigDict, PrivateAttr

from modflow_devtools.spec.formats.mf6_files import Mf6FileSpecs, convert_dfns
from modflow_devtools.spec.formats.mf6_memory import Mf6MemorySpecs, convert_memory_dfns
from modflow_devtools.spec.logical import LogicalSpec, load_logical

if TYPE_CHECKING:
    from modflow_devtools.dfns.registry import RemoteDfnRegistry
    from modflow_devtools.dfns.schema import Dfns as LegacyDfns

_EXCLUDED_STEMS = frozenset({"common", "flopy", "schema"})

_FlatDirKind = Literal["mf6_files", "mf6_memory", "legacy_dfn"]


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


def _find_subdir(root: Path, name: str) -> Path | None:
    for candidate in (root / "formats" / name, root / name):
        if candidate.is_dir():
            return candidate
    return None


def _inspect_flat_dir(root: Path) -> _FlatDirKind:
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
        if "component" in data and "type" not in data:
            return "mf6_memory"
        if "type" in data and "name" in data:
            return "mf6_files"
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


def _load_files_from_dir(root: Path) -> Mf6FileSpecs:
    if not root.is_dir():
        raise FileNotFoundError(f"Spec directory does not exist: {root}")
    if (files_dir := _find_subdir(root, "mf6_files")) is not None:
        return Mf6FileSpecs.load(files_dir)
    kind = _inspect_flat_dir(root)
    if kind == "mf6_files":
        return Mf6FileSpecs.load(root)
    if kind == "legacy_dfn":
        return convert_dfns(_load_legacy_dfns(root))
    raise FileNotFoundError(f"No mf6_files specs found in {root}")


def _load_memory_from_dir(root: Path, logical: LogicalSpec) -> Mf6MemorySpecs:
    if not root.is_dir():
        raise FileNotFoundError(f"Spec directory does not exist: {root}")
    if (mem_dir := _find_subdir(root, "mf6_memory")) is not None:
        return Mf6MemorySpecs.load(mem_dir)
    kind = _inspect_flat_dir(root)
    if kind == "mf6_memory":
        return Mf6MemorySpecs.load(root)
    if kind == "legacy_dfn":
        legacy = _load_legacy_dfns(root)
        file_specs = convert_dfns(legacy)
        return convert_memory_dfns(legacy, file_specs, logical)
    raise FileNotFoundError(f"No mf6_memory specs found in {root}")


def _resolve_logical_in_dir(root: Path | None, override: Path | None) -> LogicalSpec:
    if override is not None:
        return load_logical(override)
    if root is not None and (root / "logical" / "simulation.toml").is_file():
        return load_logical(root / "logical")
    return load_logical()


class SpecRegistry(BaseModel):
    """Base registry providing access to logical, input-file, and memory specs."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    logical_path: Path | None = None

    def model_post_init(self, _context: Any) -> None:
        if self.logical_path is not None:
            object.__setattr__(self, "logical_path", self.logical_path.expanduser().resolve())

    def logical(self) -> LogicalSpec:
        """Load the logical specification."""
        return _resolve_logical_in_dir(None, self.logical_path)

    def files(self) -> Mf6FileSpecs:
        """Load input-file format specifications."""
        raise NotImplementedError

    def memory(self) -> Mf6MemorySpecs:
        """Load runtime memory format specifications."""
        raise NotImplementedError


class LocalSpecRegistry(SpecRegistry):
    """Registry backed by a local spec directory (split layout or legacy DFNs)."""

    path: Path

    def model_post_init(self, _context: Any) -> None:
        super().model_post_init(_context)
        object.__setattr__(self, "path", self.path.expanduser().resolve())

    def logical(self) -> LogicalSpec:
        """Load the logical spec from ``logical_path``, ``<path>/logical``, or bundled defaults."""
        return _resolve_logical_in_dir(self.path, self.logical_path)

    def files(self) -> Mf6FileSpecs:
        """Load input-file specs from ``path``, converting legacy DFNs when present."""
        return _load_files_from_dir(self.path)

    def memory(self) -> Mf6MemorySpecs:
        """Load runtime memory specs from ``path``, converting legacy DFNs when present."""
        return _load_memory_from_dir(self.path, self.logical())


class RemoteSpecRegistry(SpecRegistry):
    """Registry backed by a GitHub release (wrapping the cached DFN release store)."""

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
        """Local cache directory for this release."""
        return self._dfn_registry().cache_path

    def latest_tag(self) -> str:
        """Resolve the release tag (querying the GitHub API for ``@latest``)."""
        return self._dfn_registry().latest_tag()

    def cached_tag(self) -> str | None:
        """Return the locally cached release tag without making a network request."""
        return self._dfn_registry().cached_tag()

    def sync(self, force: bool = False) -> None:
        """Download and extract release assets into the local cache."""
        self._dfn_registry().sync(force=force)

    def logical(self) -> LogicalSpec:
        """Load the logical spec without triggering a network request."""
        return _resolve_logical_in_dir(self._cached_dir(), self.logical_path)

    def files(self) -> Mf6FileSpecs:
        """Load input-file specs from the local cache, syncing first if uncached."""
        return _load_files_from_dir(self._resolve_cache_dir())

    def memory(self) -> Mf6MemorySpecs:
        """Load runtime memory specs from the local cache, syncing first if uncached."""
        cache_dir = self._resolve_cache_dir()
        logical = _resolve_logical_in_dir(cache_dir, self.logical_path)
        return _load_memory_from_dir(cache_dir, logical)

    @classmethod
    def from_ids(
        cls,
        *ids: str,
        logical_path: str | PathLike[str] | None = None,
    ) -> dict[str, RemoteSpecRegistry]:
        """Create registries from one or more ``owner/repo@tag`` release IDs."""
        lp = Path(logical_path) if logical_path is not None else None
        registries: dict[str, RemoteSpecRegistry] = {}
        for release_id in ids:
            registry = cls(release_id=release_id, logical_path=lp)
            if _auto_sync() and registry.cached_tag() is None:
                registry.sync()
            registries[release_id] = registry
        return registries

    @classmethod
    def load(
        cls,
        path: str | PathLike[str],
        logical_path: str | PathLike[str] | None = None,
    ) -> dict[str, RemoteSpecRegistry]:
        """Load registries from a TOML file listing ``releases``."""
        dfn_cls = _import_dfns_registry()
        lp = Path(logical_path) if logical_path is not None else None
        return {rid: cls(release_id=rid, logical_path=lp) for rid in dfn_cls.load(path)}

    @classmethod
    def load_default(
        cls,
        logical_path: str | PathLike[str] | None = None,
    ) -> dict[str, RemoteSpecRegistry]:
        """Load registries from bundled release config and any user overlay config."""
        dfn_cls = _import_dfns_registry()
        lp = Path(logical_path) if logical_path is not None else None
        return {rid: cls(release_id=rid, logical_path=lp) for rid in dfn_cls.load_default()}


__all__ = [
    "LocalSpecRegistry",
    "RemoteSpecRegistry",
    "SpecRegistry",
]
