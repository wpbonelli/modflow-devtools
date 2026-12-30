"""Tests for ``modflow_devtools.spec.registry``."""

from __future__ import annotations

import shutil
import warnings
from pathlib import Path
from unittest.mock import patch

import pytest

from modflow_devtools.spec import (
    CURRENT_SPEC_VERSION,
    LocalSpecRegistry,
    RemoteSpecRegistry,
    Spec,
    SpecRegistry,
    check_strict,
    load_common,
)

SNAPSHOT_V2_DEV3 = Path(__file__).parents[1] / "dfns" / "__snapshots__" / "v2.0.0.dev3"
BUNDLED_COMMON = Path(__file__).parents[2] / "modflow_devtools" / "spec" / "common.toml"


@pytest.fixture(scope="module")
def snapshot_registry() -> LocalSpecRegistry:
    return LocalSpecRegistry(path=SNAPSHOT_V2_DEV3)


@pytest.fixture(scope="module")
def converted_spec(snapshot_registry: LocalSpecRegistry) -> Spec:
    return snapshot_registry.spec()


def test_local_registry_legacy_dfn_dir(
    snapshot_registry: LocalSpecRegistry,
    converted_spec: Spec,
) -> None:
    assert snapshot_registry.path == SNAPSHOT_V2_DEV3.resolve()
    assert converted_spec.schema_version == CURRENT_SPEC_VERSION
    assert "sim-nam" in converted_spec.components
    assert converted_spec.components["gwf-npf"].memory is not None
    check_strict(converted_spec)


def test_local_registry_suppresses_legacy_dfns_warning() -> None:
    registry = LocalSpecRegistry(path=SNAPSHOT_V2_DEV3)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        spec = registry.spec()
    assert "sim-nam" in spec.components
    dfns_warnings = [w for w in caught if "modflow_devtools.dfns" in str(w.message)]
    assert dfns_warnings == []


def test_local_registry_native_dir(tmp_path: Path, converted_spec: Spec) -> None:
    converted_spec.dump_dir(tmp_path)
    registry = LocalSpecRegistry(path=tmp_path)
    loaded = registry.spec()
    assert loaded == converted_spec
    assert registry.common() == converted_spec.common


def test_local_registry_common_override_and_in_dir_common(
    tmp_path: Path,
    converted_spec: Spec,
) -> None:
    converted_spec.dump_dir(tmp_path)

    reg = LocalSpecRegistry(path=tmp_path)
    assert reg.common() == load_common()

    explicit_common = tmp_path / "custom_common.toml"
    shutil.copyfile(BUNDLED_COMMON, explicit_common)
    reg_override = LocalSpecRegistry(path=tmp_path, common_path=explicit_common)
    assert reg_override.common_path == explicit_common.resolve()
    assert reg_override.common() == load_common()


def test_local_registry_errors_on_missing_or_empty_dir(tmp_path: Path) -> None:
    missing = LocalSpecRegistry(path=tmp_path / "does_not_exist")
    with pytest.raises(FileNotFoundError):
        missing.spec()

    empty = tmp_path / "empty"
    empty.mkdir()
    empty_reg = LocalSpecRegistry(path=empty)
    with pytest.raises(FileNotFoundError):
        empty_reg.spec()


def test_base_spec_registry_abstract_methods() -> None:
    base = SpecRegistry()
    assert base.common() == load_common()
    with pytest.raises(NotImplementedError):
        base.spec()


def test_remote_registry_uses_cached_latest_without_network(
    tmp_path: Path,
    converted_spec: Spec,
) -> None:
    from modflow_devtools.dfns.registry import RemoteDfnRegistry

    tag_dir = tmp_path / "MODFLOW-ORG" / "modflow6" / "6.7.0"
    converted_spec.dump_dir(tag_dir)

    registry = RemoteSpecRegistry(release_id="MODFLOW-ORG/modflow6@latest")

    with (
        patch.object(RemoteDfnRegistry, "base_cache_path", return_value=tmp_path),
        patch("modflow_devtools.dfns.registry.urllib.request.urlopen") as mock_open,
    ):
        assert registry.cached_tag() == "6.7.0"
        loaded_common = registry.common()
        loaded_spec = registry.spec()

    mock_open.assert_not_called()
    assert "sim-nam" in loaded_spec.components
    assert loaded_spec.components["gwf-npf"].memory is not None
    assert loaded_common == load_common()


def test_remote_registry_converts_cached_legacy_dfns_without_network(tmp_path: Path) -> None:
    from modflow_devtools.dfns.registry import RemoteDfnRegistry

    tag_dir = tmp_path / "MODFLOW-ORG" / "modflow6-nightly-build" / "20260101"
    shutil.copytree(SNAPSHOT_V2_DEV3, tag_dir)

    registry = RemoteSpecRegistry(release_id="MODFLOW-ORG/modflow6-nightly-build@latest")

    with (
        patch.object(RemoteDfnRegistry, "base_cache_path", return_value=tmp_path),
        patch("modflow_devtools.dfns.registry.urllib.request.urlopen") as mock_open,
    ):
        loaded_spec = registry.spec()

    mock_open.assert_not_called()
    assert loaded_spec.schema_version == CURRENT_SPEC_VERSION
    assert "gwf-chd" in loaded_spec.components
    assert loaded_spec.components["gwf-npf"].memory is not None


def test_remote_registry_syncs_when_uncached(
    tmp_path: Path,
    converted_spec: Spec,
) -> None:
    from modflow_devtools.dfns.registry import RemoteDfnRegistry

    tag_dir = tmp_path / "MODFLOW-ORG" / "modflow6" / "6.7.0"

    def fake_sync(self: RemoteDfnRegistry, force: bool = False) -> None:
        converted_spec.dump_dir(tag_dir)

    registry = RemoteSpecRegistry(release_id="MODFLOW-ORG/modflow6@6.7.0")

    with (
        patch.object(RemoteDfnRegistry, "base_cache_path", return_value=tmp_path),
        patch.object(RemoteDfnRegistry, "sync", fake_sync),
    ):
        assert registry.cached_tag() is None
        loaded_spec = registry.spec()
        assert registry.cached_tag() == "6.7.0"

    assert "sim-nam" in loaded_spec.components


def test_remote_registry_from_ids_load_and_load_default(tmp_path: Path, monkeypatch) -> None:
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
