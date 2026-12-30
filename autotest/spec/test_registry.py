"""Tests for ``modflow_devtools.spec.registry``."""

from __future__ import annotations

import shutil
import warnings
from pathlib import Path
from unittest.mock import patch

import pytest

from modflow_devtools.spec import (
    CURRENT_FILE_SPEC_VERSION,
    CURRENT_MEMORY_SPEC_VERSION,
    LocalSpecRegistry,
    LogicalSpec,
    Mf6FileSpecs,
    Mf6MemorySpecs,
    RemoteSpecRegistry,
    SpecRegistry,
    check_logical_strict,
    check_memory_strict,
    load_logical,
)

SNAPSHOT_V2_DEV3 = Path(__file__).parents[1] / "dfns" / "__snapshots__" / "v2.0.0.dev3"
BUNDLED_LOGICAL_DIR = Path(__file__).parents[2] / "modflow_devtools" / "spec" / "logical"


@pytest.fixture(scope="module")
def snapshot_registry() -> LocalSpecRegistry:
    return LocalSpecRegistry(path=SNAPSHOT_V2_DEV3)


@pytest.fixture(scope="module")
def converted_specs(
    snapshot_registry: LocalSpecRegistry,
) -> tuple[LogicalSpec, Mf6FileSpecs, Mf6MemorySpecs]:
    return (
        snapshot_registry.logical(),
        snapshot_registry.files(),
        snapshot_registry.memory(),
    )


def test_local_registry_legacy_dfn_dir(
    snapshot_registry: LocalSpecRegistry,
    converted_specs: tuple[LogicalSpec, Mf6FileSpecs, Mf6MemorySpecs],
):
    logical, files, memory = converted_specs
    assert snapshot_registry.path == SNAPSHOT_V2_DEV3.resolve()
    assert files.schema_version == CURRENT_FILE_SPEC_VERSION
    assert memory.schema_version == CURRENT_MEMORY_SPEC_VERSION
    assert "sim-nam" in files.components
    assert "gwf-npf" in memory.components
    check_logical_strict(logical, files)
    check_memory_strict(memory, files, logical)


def test_local_registry_suppresses_legacy_dfns_warning():
    registry = LocalSpecRegistry(path=SNAPSHOT_V2_DEV3)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        files = registry.files()
    assert "sim-nam" in files.components
    dfns_warnings = [w for w in caught if "modflow_devtools.dfns" in str(w.message)]
    assert dfns_warnings == []


@pytest.mark.parametrize("nested", [False, True])
def test_local_registry_split_layout(
    tmp_path: Path,
    converted_specs: tuple[LogicalSpec, Mf6FileSpecs, Mf6MemorySpecs],
    nested: bool,
):
    _, files, memory = converted_specs
    base = tmp_path / "formats" if nested else tmp_path
    files.dump_dir(base / "mf6_files")
    memory.dump_dir(base / "mf6_memory")

    registry = LocalSpecRegistry(path=tmp_path)
    loaded_files = registry.files()
    loaded_memory = registry.memory()
    loaded_logical = registry.logical()

    assert set(loaded_files.components) == set(files.components)
    assert set(loaded_memory.components) == set(memory.components)
    assert set(loaded_logical.simulation.variants) == set(load_logical().simulation.variants)


def test_local_registry_flat_native_dirs(
    tmp_path: Path,
    converted_specs: tuple[LogicalSpec, Mf6FileSpecs, Mf6MemorySpecs],
):
    _, files, memory = converted_specs
    files_dir = tmp_path / "files_only"
    mem_dir = tmp_path / "memory_only"
    files.dump_dir(files_dir)
    memory.dump_dir(mem_dir)

    files_reg = LocalSpecRegistry(path=files_dir)
    assert set(files_reg.files().components) == set(files.components)
    with pytest.raises(FileNotFoundError, match="mf6_memory"):
        files_reg.memory()

    mem_reg = LocalSpecRegistry(path=mem_dir)
    assert set(mem_reg.memory().components) == set(memory.components)
    with pytest.raises(FileNotFoundError, match="mf6_files"):
        mem_reg.files()


def test_local_registry_logical_override_and_in_dir_logical(
    tmp_path: Path,
    converted_specs: tuple[LogicalSpec, Mf6FileSpecs, Mf6MemorySpecs],
):
    _, files, _ = converted_specs
    files.dump_dir(tmp_path / "mf6_files")
    local_logical = tmp_path / "logical"
    shutil.copytree(
        BUNDLED_LOGICAL_DIR,
        local_logical,
        ignore=shutil.ignore_patterns("__pycache__", "*.py"),
    )

    # Auto-detects <path>/logical when logical_path is not explicitly set.
    reg = LocalSpecRegistry(path=tmp_path)
    assert reg.logical().simulation.variants == load_logical().simulation.variants

    # Explicit logical_path takes precedence over <path>/logical.
    explicit_dir = tmp_path / "custom_logical"
    shutil.copytree(local_logical, explicit_dir)
    reg_override = LocalSpecRegistry(path=tmp_path, logical_path=explicit_dir)
    assert reg_override.logical_path == explicit_dir.resolve()
    assert reg_override.logical().simulation.variants == load_logical().simulation.variants


def test_local_registry_errors_on_missing_or_empty_dir(tmp_path: Path):
    missing = LocalSpecRegistry(path=tmp_path / "does_not_exist")
    with pytest.raises(FileNotFoundError):
        missing.files()
    with pytest.raises(FileNotFoundError):
        missing.memory()

    empty = tmp_path / "empty"
    empty.mkdir()
    empty_reg = LocalSpecRegistry(path=empty)
    with pytest.raises(FileNotFoundError):
        empty_reg.files()


def test_base_spec_registry_abstract_methods():
    base = SpecRegistry()
    assert base.logical().simulation.variants == load_logical().simulation.variants
    with pytest.raises(NotImplementedError):
        base.files()
    with pytest.raises(NotImplementedError):
        base.memory()


def test_remote_registry_uses_cached_latest_without_network(
    tmp_path: Path,
    converted_specs: tuple[LogicalSpec, Mf6FileSpecs, Mf6MemorySpecs],
):
    from modflow_devtools.dfns.registry import RemoteDfnRegistry

    _, files, memory = converted_specs
    tag_dir = tmp_path / "MODFLOW-ORG" / "modflow6" / "6.7.0"
    files.dump_dir(tag_dir / "mf6_files")
    memory.dump_dir(tag_dir / "mf6_memory")

    registry = RemoteSpecRegistry(release_id="MODFLOW-ORG/modflow6@latest")

    with (
        patch.object(RemoteDfnRegistry, "base_cache_path", return_value=tmp_path),
        patch("modflow_devtools.dfns.registry.urllib.request.urlopen") as mock_open,
    ):
        assert registry.cached_tag() == "6.7.0"
        loaded_logical = registry.logical()
        loaded_files = registry.files()
        loaded_memory = registry.memory()

    mock_open.assert_not_called()
    assert "sim-nam" in loaded_files.components
    assert "gwf-npf" in loaded_memory.components
    assert loaded_logical.simulation.variants == load_logical().simulation.variants


def test_remote_registry_converts_cached_legacy_dfns_without_network(tmp_path: Path):
    from modflow_devtools.dfns.registry import RemoteDfnRegistry

    tag_dir = tmp_path / "MODFLOW-ORG" / "modflow6-nightly-build" / "20260101"
    shutil.copytree(SNAPSHOT_V2_DEV3, tag_dir)

    registry = RemoteSpecRegistry(release_id="MODFLOW-ORG/modflow6-nightly-build@latest")

    with (
        patch.object(RemoteDfnRegistry, "base_cache_path", return_value=tmp_path),
        patch("modflow_devtools.dfns.registry.urllib.request.urlopen") as mock_open,
    ):
        loaded_files = registry.files()
        loaded_memory = registry.memory()

    mock_open.assert_not_called()
    assert loaded_files.schema_version == CURRENT_FILE_SPEC_VERSION
    assert loaded_memory.schema_version == CURRENT_MEMORY_SPEC_VERSION
    assert "gwf-chd" in loaded_files.components
    assert "gwf-npf" in loaded_memory.components


def test_remote_registry_syncs_when_uncached(
    tmp_path: Path,
    converted_specs: tuple[LogicalSpec, Mf6FileSpecs, Mf6MemorySpecs],
):
    from modflow_devtools.dfns.registry import RemoteDfnRegistry

    _, files, _ = converted_specs
    tag_dir = tmp_path / "MODFLOW-ORG" / "modflow6" / "6.7.0"

    def fake_sync(self: RemoteDfnRegistry, force: bool = False) -> None:
        files.dump_dir(tag_dir / "mf6_files")

    registry = RemoteSpecRegistry(release_id="MODFLOW-ORG/modflow6@6.7.0")

    with (
        patch.object(RemoteDfnRegistry, "base_cache_path", return_value=tmp_path),
        patch.object(RemoteDfnRegistry, "sync", fake_sync),
    ):
        assert registry.cached_tag() is None
        loaded_files = registry.files()
        assert registry.cached_tag() == "6.7.0"

    assert "sim-nam" in loaded_files.components


def test_remote_registry_from_ids_load_and_load_default(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("MODFLOW_DEVTOOLS_AUTO_SYNC", raising=False)

    regs = RemoteSpecRegistry.from_ids("MODFLOW-ORG/modflow6@6.7.0")
    assert list(regs) == ["MODFLOW-ORG/modflow6@6.7.0"]
    assert isinstance(regs["MODFLOW-ORG/modflow6@6.7.0"], RemoteSpecRegistry)

    cfg = tmp_path / "releases.toml"
    cfg.write_text('releases = ["MODFLOW-ORG/modflow6@6.7.0"]\n', encoding="utf-8")
    loaded = RemoteSpecRegistry.load(cfg)
    assert list(loaded) == ["MODFLOW-ORG/modflow6@6.7.0"]

    defaults = RemoteSpecRegistry.load_default()
    assert len(defaults) >= 1
    assert all(isinstance(r, RemoteSpecRegistry) for r in defaults.values())
