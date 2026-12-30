"""Tests for runtime memory metadata in the unified MODFLOW 6 specification."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from modflow_devtools.dfns.schema import Dfns
from modflow_devtools.spec import (
    ENCODING_FLAGS,
    MemoryArray,
    MemoryScalar,
    RuntimeDim,
    Spec,
    check_strict,
    convert_dfns,
    validate,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_V2_SNAPSHOTS = _REPO_ROOT / "autotest" / "dfns" / "__snapshots__" / "v2.0.0.dev3"


@pytest.fixture(scope="module")
def legacy_dfns() -> Dfns:
    return Dfns.load(_V2_SNAPSHOTS)


@pytest.fixture(scope="module")
def full_spec(legacy_dfns: Dfns) -> Spec:
    return convert_dfns(legacy_dfns)


def test_convert_full_corpus_memory_counts(legacy_dfns: Dfns, full_spec: Spec) -> None:
    expected_comps = {
        name for name, comp in legacy_dfns.components.items() if comp.memory or comp.runtime_dims
    }
    actual_comps = {
        name for name, comp in full_spec.components.items() if comp.memory or comp.runtime_dims
    }
    assert actual_comps == expected_comps
    assert len(actual_comps) == 114
    assert sum(len(c.memory or {}) for c in full_spec.components.values()) == 1256
    assert sum(1 for c in full_spec.components.values() if c.runtime_dims) == 77

    assert validate(full_spec) == []
    check_strict(full_spec)


def test_stress_bound_and_nodelist_alignment(full_spec: Spec) -> None:
    expected_bounds = {
        "gwf-chd": ["head"],
        "gwf-chdg": ["head"],
        "gwf-drn": ["elev", "cond"],
        "gwf-drng": ["elev", "cond"],
        "gwf-evt": ["surface", "rate", "depth", "petm0"],
        "gwf-evta": ["surface", "rate", "depth"],
        "gwf-ghb": ["bhead", "cond"],
        "gwf-ghbg": ["bhead", "cond"],
        "gwf-rch": ["recharge"],
        "gwf-rcha": ["recharge"],
        "gwf-riv": ["stage", "cond", "rbot"],
        "gwf-rivg": ["stage", "cond", "rbot"],
        "gwf-wel": ["q"],
        "gwf-welg": ["q"],
        "gwt-cnc": ["conc"],
        "gwe-ctp": ["temp"],
    }
    for cname, cols in expected_bounds.items():
        mem = full_spec.components[cname].memory
        assert mem is not None
        bound = mem["bound"]
        assert bound.logical_source == cols
        assert bound.file_source == cols
        assert bound.settable is True

    rcha_mem = full_spec.components["gwf-rcha"].memory
    evta_mem = full_spec.components["gwf-evta"].memory
    assert rcha_mem is not None and evta_mem is not None
    assert rcha_mem["nodelist"].logical_source == "cellid"
    assert rcha_mem["nodelist"].file_source == "irch"
    assert evta_mem["nodelist"].logical_source == "cellid"
    assert evta_mem["nodelist"].file_source == "ievt"

    for grid_pkg in ("gwf-chdg", "gwf-drng", "gwf-ghbg", "gwf-rivg", "gwf-welg"):
        mem = full_spec.components[grid_pkg].memory
        assert mem is not None
        nl = mem["nodelist"]
        assert nl.logical_source == "cellid"
        assert nl.file_source is None
        assert nl.settable is True

    for cname in ("gwf-chd", "gwf-rcha", "gwf-welg", "exg-gwfgwf"):
        mem = full_spec.components[cname].memory
        assert mem is not None
        assert mem["naux"].logical_source == "auxiliary"
        assert mem["naux"].file_source == "auxiliary"
        assert mem["auxname_cst"].logical_source == "auxiliary"
        assert mem["auxname_cst"].file_source == "auxiliary"


def test_apt_model_and_derived_alignments(full_spec: Spec) -> None:
    def var(cname: str, vname: str):
        mem = full_spec.components[cname].memory
        assert mem is not None
        return mem[vname]

    assert var("gwf-nam", "x").logical_source == "head"
    assert var("gwt-nam", "x").logical_source == "concentration"
    assert var("gwe-nam", "x").logical_source == "temperature"
    assert var("chf-nam", "x").logical_source == "stage"
    assert var("olf-nam", "x").logical_source == "stage"

    assert var("gwt-lkt", "xnewpak").logical_source == "concentration"
    assert var("gwt-lkt", "concrain").logical_source == "rainfall"
    assert var("gwt-lkt", "conciflw").logical_source == "ext-inflow"

    assert var("gwe-sfe", "xnewpak").logical_source == "temperature"
    assert var("gwe-sfe", "temprain").logical_source == "rainfall"
    assert var("gwe-sfe", "tempiflw").logical_source == "inflow"

    condsat = var("gwf-npf", "condsat")
    assert condsat.logical_source == ["k", "k22", "k33"]
    assert condsat.file_source == ["k", "k22", "k33"]

    ipc = var("sln-ims", "ipc")
    assert ipc.logical_source == [
        "linear_acceleration",
        "preconditioner_levels",
        "preconditioner_drop_tolerance",
    ]


def test_encoding_flags_catalog(full_spec: Spec) -> None:
    found = {
        (cname, vname): list(var.encoding_flags)
        for cname, comp in full_spec.components.items()
        for vname, var in (comp.memory or {}).items()
        if var.encoding_flags
    }
    assert found == ENCODING_FLAGS
    assert full_spec.encoded_variables("gwf-npf") == {
        "k22": ["k22overk"],
        "k33": ["k33overk"],
    }
    assert full_spec.encoded_variables("gwf-sto") == {"ss": ["storagecoefficient"]}
    assert full_spec.encoded_variables("gwf-wel") == {"flowred": ["flow_reduction_length"]}
    assert full_spec.encoded_variables("gwf-csub") == {"cg_ske_cr": ["compression_indices"]}


def test_settable_distinction(full_spec: Spec) -> None:
    for comp in full_spec.components.values():
        for var in (comp.memory or {}).values():
            assert isinstance(var.settable, bool)

    npf_vars = full_spec.components["gwf-npf"].memory
    assert npf_vars is not None
    assert npf_vars["ipakcb"].settable is False
    assert npf_vars["ipakcb"].logical_source is None
    assert npf_vars["ik22overk"].settable is False
    assert npf_vars["ik22overk"].logical_source is None
    assert npf_vars["k11"].settable is True
    assert npf_vars["k22"].settable is True

    sto_vars = full_spec.components["gwf-sto"].memory
    assert sto_vars is not None
    assert sto_vars["istor_coef"].settable is False
    assert sto_vars["ss"].settable is True
    assert sto_vars["sy"].settable is True

    csub_vars = full_spec.components["gwf-csub"].memory
    assert csub_vars is not None
    assert csub_vars["cellid_pkgdata"].settable is False
    assert csub_vars["ninterbeds"].settable is False
    assert csub_vars["cg_ske_cr"].settable is True

    lak_vars = full_spec.components["gwf-lak"].memory
    assert lak_vars is not None
    assert lak_vars["options_filein"].settable is False
    assert lak_vars["tables_filein"].settable is False
    assert lak_vars["conndata_ifno"].settable is False

    sto_settable = full_spec.settable_variables("gwf-sto")
    assert set(sto_settable) == {"iconvert", "ss", "sy"}


def test_runtime_dim_scope_visibility(full_spec: Spec) -> None:
    comps = dict(full_spec.components)
    comps["sim-nam"] = comps["sim-nam"].model_copy(
        update={
            "runtime_dims": {
                **(comps["sim-nam"].runtime_dims or {}),
                "nsim_rt": RuntimeDim(set_in="ar", scope="simulation"),
            }
        }
    )
    comps["gwf-dis"] = comps["gwf-dis"].model_copy(
        update={
            "runtime_dims": {
                **(comps["gwf-dis"].runtime_dims or {}),
                "nact_model": RuntimeDim(set_in="ar", scope="model"),
            }
        }
    )
    comps["gwf-npf"] = comps["gwf-npf"].model_copy(
        update={
            "runtime_dims": {
                **(comps["gwf-npf"].runtime_dims or {}),
                "njas_local": RuntimeDim(set_in="ar", scope="component"),
            }
        }
    )
    modified = Spec(common=full_spec.common, components=comps)
    tvk_rdims = modified.runtime_dims_for("utl-tvk")
    assert {"nsim_rt", "nact_model", "njas_local"} <= tvk_rdims
    gwt_ic_rdims = modified.runtime_dims_for("gwt-ic")
    assert "nsim_rt" in gwt_ic_rdims
    assert "nact_model" not in gwt_ic_rdims
    assert "njas_local" not in gwt_ic_rdims


def test_memory_schema_rejects_invalid_constructs() -> None:
    with pytest.raises(ValidationError):
        MemoryScalar(type="integer", source="save_flows")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        MemoryScalar(type="integer", readonly=True)  # type: ignore[call-arg]

    with pytest.raises(ValidationError, match="settable=True"):
        MemoryArray(dtype="double", shape=["nbound"], set_in="fc", settable=True)

    with pytest.raises(ValidationError, match="settable=True"):
        MemoryArray(dtype="double", shape=["nbound"], set_in=["rp", "cq"], settable=True)

    with pytest.raises(ValidationError, match="plain dimension identifier"):
        MemoryArray(dtype="double", shape=["nbound-1"], set_in="rp")

    with pytest.raises(ValidationError, match="Duplicate"):
        MemoryArray(
            dtype="double",
            shape=["nodes"],
            encoding_flags=["k22overk", "k22overk"],
        )


def test_validator_catches_memory_violations(full_spec: Spec) -> None:
    comps = dict(full_spec.components)
    comps["gwf-sto"] = comps["gwf-sto"].model_copy(
        update={
            "memory": {
                "bad_shape": MemoryArray(
                    dtype="double",
                    shape=["no_such_dim"],
                    set_in="ar",
                ),
                "bad_file_src": MemoryScalar(
                    type="integer",
                    set_in="ar",
                    file_source="nonexistent_field",
                ),
                "bad_logical_src": MemoryScalar(
                    type="integer",
                    set_in="ar",
                    logical_source="nonexistent_logical",
                ),
                "bad_flag_label": MemoryArray(
                    dtype="double",
                    shape=["nodes"],
                    set_in="ar",
                    encoding_flags=["save_flows"],
                ),
                "bad_flag_owner": MemoryArray(
                    dtype="double",
                    shape=["nodes"],
                    set_in="ar",
                    encoding_flags=["k22overk"],
                ),
                "bad_settable_directive": MemoryScalar(
                    type="integer",
                    set_in="ar",
                    settable=True,
                    file_source="save_flows",
                ),
            }
        }
    )
    bad_spec = Spec(common=full_spec.common, components=comps)

    issues = validate(bad_spec)
    checks = {(i.check, i.subject) for i in issues}
    assert ("memory_shape", "gwf-sto.bad_shape") in checks
    assert ("memory_file_source", "gwf-sto.bad_file_src") in checks
    assert ("memory_logical_source", "gwf-sto.bad_logical_src") in checks
    assert ("memory_encoding_flag", "gwf-sto.bad_flag_label") in checks
    assert ("memory_encoding_flag", "gwf-sto.bad_flag_owner") in checks
    assert ("memory_directive_not_settable", "gwf-sto.bad_settable_directive") in checks

    with pytest.raises(ValueError, match="Specification validation failed"):
        check_strict(bad_spec)
