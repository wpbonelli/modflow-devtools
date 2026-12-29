"""Tests for Layer 3b (``formats/mf6_memory/``) runtime memory IDL and cross-layer checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from modflow_devtools.dfns.schema import Dfns
from modflow_devtools.spec import (
    Mf6FileSpecs,
    Mf6MemorySpecs,
    check_memory_strict,
    convert_dfns,
    convert_memory_dfns,
    load_logical,
    validate_memory,
)
from modflow_devtools.spec.formats.mf6_memory import (
    ENCODING_FLAGS,
    MemoryArray,
    MemoryComponentSpec,
    MemoryScalar,
    RuntimeDim,
    component_json_schema,
)
from modflow_devtools.spec.logical import LogicalSpec

_REPO_ROOT = Path(__file__).resolve().parents[2]
_V2_SNAPSHOTS = _REPO_ROOT / "autotest" / "dfns" / "__snapshots__" / "v2.0.0.dev3"
_SCHEMA_JSON = _REPO_ROOT / "modflow_devtools" / "spec" / "formats" / "mf6_memory" / "schema.json"


@pytest.fixture(scope="module")
def legacy_dfns() -> Dfns:
    return Dfns.load(_V2_SNAPSHOTS)


@pytest.fixture(scope="module")
def logical_spec() -> LogicalSpec:
    return load_logical()


@pytest.fixture(scope="module")
def file_specs(legacy_dfns: Dfns) -> Mf6FileSpecs:
    return convert_dfns(legacy_dfns)


@pytest.fixture(scope="module")
def memory_specs(
    legacy_dfns: Dfns,
    file_specs: Mf6FileSpecs,
    logical_spec: LogicalSpec,
) -> Mf6MemorySpecs:
    return convert_memory_dfns(legacy_dfns, file_specs, logical_spec)


def test_convert_full_corpus_and_validate_cross_layer(
    legacy_dfns: Dfns,
    file_specs: Mf6FileSpecs,
    logical_spec: LogicalSpec,
    memory_specs: Mf6MemorySpecs,
) -> None:
    expected_comps = {
        name for name, comp in legacy_dfns.components.items() if comp.memory or comp.runtime_dims
    }
    assert set(memory_specs.components) == expected_comps
    assert len(memory_specs.components) == 114
    assert sum(len(c.variables) for c in memory_specs.components.values()) == 1256
    assert sum(1 for c in memory_specs.components.values() if c.runtime_dims) == 77

    assert validate_memory(memory_specs, file_specs, logical_spec) == []
    check_memory_strict(memory_specs, file_specs, logical_spec)


def test_toml_roundtrip_full_corpus(memory_specs: Mf6MemorySpecs, tmp_path: Path) -> None:
    written = memory_specs.dump_dir(tmp_path)
    assert len(written) == len(memory_specs.components)
    reloaded = Mf6MemorySpecs.load(tmp_path)
    assert reloaded == memory_specs


def test_schema_json_up_to_date() -> None:
    assert _SCHEMA_JSON.is_file()
    on_disk = json.loads(_SCHEMA_JSON.read_text(encoding="utf-8"))
    assert on_disk == component_json_schema()


def test_stress_bound_and_nodelist_alignment(memory_specs: Mf6MemorySpecs) -> None:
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
        bound = memory_specs.components[cname].variables["bound"]
        assert bound.logical_source == cols
        assert bound.file_source == cols
        assert bound.settable is True

    # Layer-array and grid-array nodelist alignment to logical cellid.
    assert memory_specs.components["gwf-rcha"].variables["nodelist"].logical_source == "cellid"
    assert memory_specs.components["gwf-rcha"].variables["nodelist"].file_source == "irch"
    assert memory_specs.components["gwf-evta"].variables["nodelist"].logical_source == "cellid"
    assert memory_specs.components["gwf-evta"].variables["nodelist"].file_source == "ievt"
    for grid_pkg in ("gwf-chdg", "gwf-drng", "gwf-ghbg", "gwf-rivg", "gwf-welg"):
        nl = memory_specs.components[grid_pkg].variables["nodelist"]
        assert nl.logical_source == "cellid"
        assert nl.file_source is None
        assert nl.settable is True

    # Auxiliary scalars map to options.auxiliary.
    for cname in ("gwf-chd", "gwf-rcha", "gwf-welg", "exg-gwfgwf"):
        comp = memory_specs.components[cname]
        assert comp.variables["naux"].logical_source == "auxiliary"
        assert comp.variables["naux"].file_source == "auxiliary"
        assert comp.variables["auxname_cst"].logical_source == "auxiliary"
        assert comp.variables["auxname_cst"].file_source == "auxiliary"


def test_apt_model_and_derived_alignments(memory_specs: Mf6MemorySpecs) -> None:
    assert memory_specs.components["gwf-nam"].variables["x"].logical_source == "head"
    assert memory_specs.components["gwt-nam"].variables["x"].logical_source == "concentration"
    assert memory_specs.components["gwe-nam"].variables["x"].logical_source == "temperature"
    assert memory_specs.components["chf-nam"].variables["x"].logical_source == "stage"
    assert memory_specs.components["olf-nam"].variables["x"].logical_source == "stage"

    lkt = memory_specs.components["gwt-lkt"].variables
    assert lkt["xnewpak"].logical_source == "concentration"
    assert lkt["concrain"].logical_source == "rainfall"
    assert lkt["conciflw"].logical_source == "ext-inflow"

    sfe = memory_specs.components["gwe-sfe"].variables
    assert sfe["xnewpak"].logical_source == "temperature"
    assert sfe["temprain"].logical_source == "rainfall"
    assert sfe["tempiflw"].logical_source == "inflow"

    condsat = memory_specs.components["gwf-npf"].variables["condsat"]
    assert condsat.logical_source == ["k", "k22", "k33"]
    assert condsat.file_source == ["k", "k22", "k33"]

    ipc = memory_specs.components["sln-ims"].variables["ipc"]
    assert ipc.logical_source == [
        "linear_acceleration",
        "preconditioner_levels",
        "preconditioner_drop_tolerance",
    ]


def test_encoding_flags_catalog(memory_specs: Mf6MemorySpecs) -> None:
    found = {
        (cname, vname): list(var.encoding_flags)
        for cname, comp in memory_specs.components.items()
        for vname, var in comp.variables.items()
        if var.encoding_flags
    }
    assert found == ENCODING_FLAGS
    assert memory_specs.encoded_variables("gwf-npf") == {
        "k22": ["k22overk"],
        "k33": ["k33overk"],
    }
    assert memory_specs.encoded_variables("gwf-sto") == {"ss": ["storagecoefficient"]}
    assert memory_specs.encoded_variables("gwf-wel") == {"flowred": ["flow_reduction_length"]}
    assert memory_specs.encoded_variables("gwf-csub") == {"cg_ske_cr": ["compression_indices"]}


def test_settable_distinction(memory_specs: Mf6MemorySpecs) -> None:
    for comp in memory_specs.components.values():
        for var in comp.variables.values():
            assert var.settable is not None
            if var.readonly:
                assert var.settable is False

    # Directives, layout flags, dimensions, and IDM staging vars are not settable.
    npf_vars = memory_specs.components["gwf-npf"].variables
    assert npf_vars["ipakcb"].settable is False
    assert npf_vars["ipakcb"].logical_source is None
    assert npf_vars["ik22overk"].settable is False
    assert npf_vars["ik22overk"].logical_source is None
    assert npf_vars["k11"].settable is True
    assert npf_vars["k22"].settable is True

    sto_vars = memory_specs.components["gwf-sto"].variables
    assert sto_vars["istor_coef"].settable is False
    assert sto_vars["ss"].settable is True
    assert sto_vars["sy"].settable is True

    csub_vars = memory_specs.components["gwf-csub"].variables
    assert csub_vars["cellid_pkgdata"].settable is False
    assert csub_vars["ninterbeds"].settable is False
    assert csub_vars["cg_ske_cr"].settable is True

    lak_vars = memory_specs.components["gwf-lak"].variables
    assert lak_vars["options_filein"].settable is False
    assert lak_vars["tables_filein"].settable is False
    assert lak_vars["conndata_ifno"].settable is False

    # Settable query convenience method.
    sto_settable = memory_specs.settable_variables("gwf-sto")
    assert set(sto_settable) == {"iconvert", "ss", "sy"}


def test_runtime_dim_scope_visibility(file_specs: Mf6FileSpecs) -> None:
    specs = Mf6MemorySpecs(
        components={
            "sim-nam": MemoryComponentSpec(
                component="sim-nam",
                runtime_dims={"nsim_rt": RuntimeDim(set_in="ar", scope="simulation")},
            ),
            "gwf-dis": MemoryComponentSpec(
                component="gwf-dis",
                runtime_dims={"nact_model": RuntimeDim(set_in="ar", scope="model")},
            ),
            "gwf-npf": MemoryComponentSpec(
                component="gwf-npf",
                runtime_dims={"njas_local": RuntimeDim(set_in="ar", scope="component")},
            ),
            "utl-tvk": MemoryComponentSpec(
                component="utl-tvk",
                variables={
                    "arr": MemoryArray(
                        dtype="double",
                        shape=["nsim_rt", "nact_model", "njas_local"],
                        set_in="ad",
                    )
                },
            ),
        }
    )
    tvk_rdims = specs.runtime_dims_for("utl-tvk", file_specs)
    assert {"nsim_rt", "nact_model", "njas_local"} <= tvk_rdims
    # Model-scoped gwf-dis runtime dim is not visible to gwt-ic.
    gwt_ic_rdims = specs.runtime_dims_for("gwt-ic", file_specs)
    assert "nsim_rt" in gwt_ic_rdims
    assert "nact_model" not in gwt_ic_rdims
    assert "njas_local" not in gwt_ic_rdims


def test_schema_rejects_invalid_constructs() -> None:
    # Legacy `source` field is forbidden.
    with pytest.raises(ValidationError):
        MemoryScalar(type="integer", source="save_flows")  # type: ignore[call-arg]

    # fc / cq hook requires readonly=True.
    with pytest.raises(ValidationError, match="readonly=True"):
        MemoryArray(dtype="double", shape=["nbound"], set_in="fc", readonly=False)

    with pytest.raises(ValidationError, match="readonly=True"):
        MemoryArray(dtype="double", shape=["nbound"], set_in=["rp", "cq"], readonly=False)

    # readonly=True cannot be settable=True.
    with pytest.raises(ValidationError, match="settable=True"):
        MemoryScalar(type="integer", set_in="ar", readonly=True, settable=True)

    # Shape elements must be plain identifiers.
    with pytest.raises(ValidationError, match="plain dimension identifier"):
        MemoryArray(dtype="double", shape=["nbound-1"], set_in="rp")

    # Duplicate encoding_flags rejected.
    with pytest.raises(ValidationError, match="Duplicate"):
        MemoryArray(
            dtype="double",
            shape=["nodes"],
            encoding_flags=["k22overk", "k22overk"],
        )


def test_validator_catches_cross_layer_violations(
    file_specs: Mf6FileSpecs,
    logical_spec: LogicalSpec,
) -> None:
    bad_specs = Mf6MemorySpecs(
        components={
            "no-such-comp": MemoryComponentSpec(
                component="no-such-comp",
                variables={"v": MemoryScalar(type="integer", set_in="ar")},
            ),
            "gwf-sto": MemoryComponentSpec(
                component="gwf-sto",
                variables={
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
                        encoding_flags=["save_flows"],  # directive, not layout
                    ),
                    "bad_flag_owner": MemoryArray(
                        dtype="double",
                        shape=["nodes"],
                        set_in="ar",
                        encoding_flags=["k22overk"],  # layout, but on gwf-npf not gwf-sto
                    ),
                    "bad_settable_directive": MemoryScalar(
                        type="integer",
                        set_in="ar",
                        settable=True,
                        file_source="save_flows",
                    ),
                },
            ),
        }
    )

    issues = validate_memory(bad_specs, file_specs, logical_spec)
    checks = {(i.check, i.subject) for i in issues}
    assert ("memory_component", "no-such-comp") in checks
    assert ("memory_shape", "gwf-sto.bad_shape") in checks
    assert ("memory_file_source", "gwf-sto.bad_file_src") in checks
    assert ("memory_logical_source", "gwf-sto.bad_logical_src") in checks
    assert ("memory_encoding_flag", "gwf-sto.bad_flag_label") in checks
    assert ("memory_encoding_flag", "gwf-sto.bad_flag_owner") in checks
    assert ("memory_directive_not_settable", "gwf-sto.bad_settable_directive") in checks

    with pytest.raises(ValueError, match="Memory specification validation failed"):
        check_memory_strict(bad_specs, file_specs, logical_spec)
