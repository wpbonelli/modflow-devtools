"""Tests for SQLite relational constraints (``logical/constraints.sql``)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from modflow_devtools.dfns.schema import Dfns
from modflow_devtools.spec.formats.mf6_files import Mf6FileSpecs, convert_dfns
from modflow_devtools.spec.logical import (
    LogicalSpec,
    build_static_catalog,
    check_constraints_strict,
    create_constraint_db,
    diagnose_constraints,
    evaluate_constraints,
    export_constraints_sql,
    load_constraints_sql,
    load_logical,
    validate_constraints,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_V2_SNAPSHOTS = _REPO_ROOT / "autotest" / "dfns" / "__snapshots__" / "v2.0.0.dev3"


@pytest.fixture(scope="module")
def logical_spec() -> LogicalSpec:
    return load_logical()


@pytest.fixture(scope="module")
def file_specs() -> Mf6FileSpecs:
    return convert_dfns(Dfns.load(_V2_SNAPSHOTS))


def _seed_valid_simulation(conn: sqlite3.Connection) -> None:
    """Populate a valid coupled GWF + GWT + MVR + MVT + LAK/LKT + SFR + SSM + SPC + OBS sim."""
    conn.executemany(
        "INSERT INTO tdis_period VALUES (?, ?, ?)",
        [(1, 10.0, 1), (2, 10.0, 1)],
    )
    conn.executemany(
        "INSERT INTO model VALUES (?, ?, ?)",
        [
            ("gwf1", "gwf-nam", "gwf-dis"),
            ("gwt1", "gwt-nam", "gwt-dis"),
            ("chf1", "chf-nam", "chf-disv1d"),
            ("olf1", "olf-nam", "olf-dis2d"),
        ],
    )
    conn.executemany(
        "INSERT INTO model_grid_dim VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("gwf1", 1, 5, 5, 25, 25),
            ("gwt1", 1, 5, 5, 25, 25),
        ],
    )
    conn.executemany(
        "INSERT INTO solution VALUES (?, ?, ?)",
        [("ims1", "sln-ims", 1)],
    )
    conn.executemany(
        "INSERT INTO solution_model VALUES (?, ?)",
        [("ims1", "gwf1"), ("ims1", "gwt1"), ("ims1", "chf1"), ("ims1", "olf1")],
    )
    conn.executemany(
        "INSERT INTO exchange VALUES (?, ?, ?, ?)",
        [("exg1", "exg-gwfgwt", "gwf1", "gwt1")],
    )
    conn.executemany(
        "INSERT INTO package VALUES (?, ?, ?)",
        [
            ("gwf1", "dis", "gwf-dis"),
            ("gwf1", "npf", "gwf-npf"),
            ("gwf1", "wel1", "gwf-wel"),
            ("gwf1", "rch1", "gwf-rcha"),
            ("gwf1", "lak1", "gwf-lak"),
            ("gwf1", "sfr1", "gwf-sfr"),
            ("gwf1", "mvr1", "gwf-mvr"),
            ("gwt1", "dis", "gwt-dis"),
            ("gwt1", "ssm1", "gwt-ssm"),
            ("gwt1", "lkt1", "gwt-lkt"),
            ("gwt1", "mvt1", "gwt-mvt"),
            ("chf1", "dis", "chf-disv1d"),
            ("chf1", "cxs1", "chf-cxs"),
            ("chf1", "dfw1", "chf-dfw"),
            ("olf1", "dis", "olf-dis2d"),
            ("olf1", "dfw1", "olf-dfw"),
        ],
    )
    conn.executemany(
        "INSERT INTO pkg_option VALUES (?, ?, ?, ?)",
        [
            ("gwf1", "wel1", "mover", "true"),
            ("gwf1", "wel1", "boundnames", "true"),
            ("gwf1", "wel1", "auxmultname", "mult"),
            ("gwf1", "lak1", "mover", "true"),
            ("gwf1", "lak1", "boundnames", "true"),
            ("gwf1", "sfr1", "mover", "true"),
            ("gwf1", "sfr1", "storage", "true"),
            ("gwf1", "sfr1", "ats_courant", "true"),
            ("gwt1", "lkt1", "flow_package_name", "lak1"),
        ],
    )
    conn.executemany(
        "INSERT INTO pkg_dim VALUES (?, ?, ?, ?)",
        [("gwf1", "wel1", "maxbound", 3)],
    )
    conn.executemany(
        "INSERT INTO pkg_aux VALUES (?, ?, ?)",
        [("gwf1", "wel1", "conc"), ("gwf1", "wel1", "mult")],
    )
    conn.executemany(
        "INSERT INTO pkg_boundname VALUES (?, ?, ?)",
        [("gwf1", "wel1", "well_a"), ("gwf1", "lak1", "lake_1")],
    )
    conn.executemany(
        "INSERT INTO role_key VALUES (?, ?, ?, ?)",
        [
            ("gwf1", "lak1", "mover_receiver", 1),
            ("gwf1", "sfr1", "mover_provider", 1),
            ("gwf1", "sfr1", "mover_receiver", 1),
        ],
    )
    conn.executemany(
        "INSERT INTO mvr_pkg VALUES (?, ?, ?, ?)",
        [("gwf1", "mvr1", "gwf1", "wel1"), ("gwf1", "mvr1", "gwf1", "lak1")],
    )
    conn.executemany(
        "INSERT INTO mvr_period VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [("gwf1", "mvr1", 1, "gwf1", "wel1", 1, "gwf1", "lak1", 1)],
    )
    conn.executemany(
        "INSERT INTO spc VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("spc_wel", "ssm1", "gwt1", "utl-spc", "wel1", 0, 3),
            ("spca_rch", "ssm1", "gwt1", "utl-spca", "rch1", 0, 25),
        ],
    )
    conn.executemany(
        "INSERT INTO ssm_fileinput VALUES (?, ?, ?, ?)",
        [
            ("gwt1", "ssm1", "wel1", "spc_wel"),
            ("gwt1", "ssm1", "rch1", "spca_rch"),
        ],
    )
    conn.executemany(
        "INSERT INTO spc_entry VALUES (?, ?, ?)",
        [("spc_wel", 1, 1), ("spc_wel", 1, 2)],
    )
    conn.executemany(
        "INSERT INTO hpc_partition VALUES (?, ?)",
        [("hpc1", "gwf1"), ("hpc1", "gwt1")],
    )
    conn.executemany("INSERT INTO cxs_section VALUES (?, ?)", [("chf1", 1)])
    conn.executemany("INSERT INTO cxs_ref VALUES (?, ?, ?)", [("chf1", "dfw1", 1)])
    conn.executemany(
        "INSERT INTO obs_entry VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("gwf1", "wel1", "gwf-wel", "wel", "boundname", "well_a", "none", ""),
            ("gwf1", "lak1", "gwf-lak", "lak", "integer", "1", "boundname", "lake_1"),
            ("gwf1", "gwf1", "gwf-nam", "head", "cellid", "1", "none", ""),
            ("gwf1", "gwf1", "gwf-nam", "flow-ja-face", "cellid", "1", "cellid", "2"),
        ],
    )
    conn.executemany(
        "INSERT INTO sfr_conn VALUES (?, ?, ?, ?, ?)",
        [
            ("gwf1", "sfr1", 1, 2, "downstream"),
            ("gwf1", "sfr1", 2, 1, "upstream"),
            ("gwf1", "sfr1", 2, 3, "downstream"),
            ("gwf1", "sfr1", 3, 2, "upstream"),
        ],
    )


def test_packaged_constraints_validate_cleanly_against_corpus(
    logical_spec: LogicalSpec,
    file_specs: Mf6FileSpecs,
) -> None:
    issues = validate_constraints(logical=logical_spec, file_specs=file_specs)
    assert issues == []
    check_constraints_strict(logical=logical_spec, file_specs=file_specs)

    catalog = build_static_catalog(logical_spec, file_specs)
    assert len(catalog["model_spec"]) == 6
    assert len(catalog["exchange_spec"]) == 8
    assert len(catalog["apt_component"]) == 8
    assert len(catalog["obs_form"]) > 300
    assert len(catalog["role_impl"]) == 53


def test_export_constraints_sql_executes_standalone(
    logical_spec: LogicalSpec,
    file_specs: Mf6FileSpecs,
) -> None:
    script = export_constraints_sql(logical_spec, file_specs)
    assert "WITH RECURSIVE" in script
    assert "COLLATE NOCASE" in script
    conn = sqlite3.connect(":memory:")
    conn.executescript(script)
    _seed_valid_simulation(conn)
    assert evaluate_constraints(conn) == []


def test_valid_simulation_passes_with_zero_violations_and_case_insensitivity(
    logical_spec: LogicalSpec,
    file_specs: Mf6FileSpecs,
) -> None:
    conn = create_constraint_db(logical_spec, file_specs)
    _seed_valid_simulation(conn)

    assert evaluate_constraints(conn) == []

    # Mixed-case identifiers must match via COLLATE NOCASE across joins, UNION, and CTE views
    conn.execute(
        "INSERT INTO obs_entry VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("GWF1", "WEL1", "GWF-WEL", "WEL", "boundname", "WELL_A", "none", ""),
    )
    conn.execute("INSERT INTO hpc_partition VALUES (?, ?)", ("hpc1", "GWF1"))
    conn.execute(
        "INSERT INTO sfr_conn VALUES (?, ?, ?, ?, ?)",
        ("GWF1", "SFR1", 3, 4, "DOWNSTREAM"),
    )
    conn.execute(
        "INSERT INTO sfr_conn VALUES (?, ?, ?, ?, ?)",
        ("gwf1", "sfr1", 4, 3, "upstream"),
    )
    assert evaluate_constraints(conn) == []

    diagnostics = diagnose_constraints(conn)
    assert len(diagnostics) == 46
    assert all(d.violation_count == 0 for d in diagnostics)
    by_rule = {d.rule: d for d in diagnostics}
    assert by_rule["err_mvr_not_mover"].exercised
    assert by_rule["err_obs_boundname_without_option"].exercised
    assert by_rule["warn_sfr_cycle"].exercised


def test_exchange_solution_hpc_and_cxs_violations(
    logical_spec: LogicalSpec,
    file_specs: Mf6FileSpecs,
) -> None:
    conn = create_constraint_db(logical_spec, file_specs)
    conn.executemany(
        "INSERT INTO model VALUES (?, ?, ?)",
        [
            ("gwf1", "gwf-nam", "gwf-dis"),
            ("gwf2", "gwf-nam", "gwf-dis"),
            ("gwt1", "gwt-nam", "gwt-dis"),
            ("prt1", "prt-nam", "prt-dis"),
        ],
    )
    conn.executemany(
        "INSERT INTO model_grid_dim VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("gwf1", 1, 5, 5, 25, 25),
            ("gwt1", 2, 5, 5, 50, 50),  # mismatched nlay & nodes
        ],
    )
    conn.executemany(
        "INSERT INTO solution VALUES (?, ?, ?)",
        [("ims1", "sln-ims", 1), ("ims2", "sln-ims", 1)],
    )
    conn.executemany(
        "INSERT INTO solution_model VALUES (?, ?)",
        [
            ("ims1", "gwf1"),
            ("ims2", "gwf2"),  # different solution from gwf1
            ("ims1", "prt1"),  # prt-nam requires sln-ems, not sln-ims
            ("ims1", "ghost_model"),  # unknown model
            # gwt1 left unassigned
        ],
    )
    conn.executemany(
        "INSERT INTO exchange VALUES (?, ?, ?, ?)",
        [
            ("exg_ff", "exg-gwfgwf", "gwf1", "gwf2"),
            ("exg_ft", "exg-gwfgwt", "gwf1", "gwt1"),
            ("exg_bad_type", "exg-gwfgwt", "gwt1", "gwf1"),  # reversed types
            ("exg_unknown", "exg-gwfgwf", "gwf1", "missing_m"),
        ],
    )
    conn.execute("INSERT INTO hpc_partition VALUES (?, ?)", ("hpc1", "missing_m"))
    conn.execute("INSERT INTO cxs_ref VALUES (?, ?, ?)", ("gwf1", "dfw1", 99))

    fired = {v.rule for v in evaluate_constraints(conn)}
    assert {
        "err_exchange_unknown_model",
        "err_exchange_model_type",
        "err_solution_unknown_model",
        "err_model_unassigned_solution",
        "err_solution_type_mismatch",
        "err_exchange_different_solutions",
        "err_flow_transport_grid_mismatch",
        "err_hpc_unknown_model",
        "err_cxs_unknown_section",
    }.issubset(fired)


def test_mvr_and_modelnames_violations(
    logical_spec: LogicalSpec,
    file_specs: Mf6FileSpecs,
) -> None:
    conn = create_constraint_db(logical_spec, file_specs)
    conn.executemany(
        "INSERT INTO model VALUES (?, ?, ?)",
        [
            ("gwf1", "gwf-nam", "gwf-dis"),
            ("gwf2", "gwf-nam", "gwf-dis"),
            ("gwf3", "gwf-nam", "gwf-dis"),
        ],
    )
    conn.execute(
        "INSERT INTO exchange VALUES (?, ?, ?, ?)",
        ("exg12", "exg-gwfgwf", "gwf1", "gwf2"),
    )
    conn.executemany(
        "INSERT INTO package VALUES (?, ?, ?)",
        [
            ("gwf1", "wel1", "gwf-wel"),
            ("gwf1", "drn1", "gwf-drn"),  # no MOVER option
            ("gwf1", "chd1", "gwf-chd"),  # not a mover role at all
            ("gwf2", "lak1", "gwf-lak"),
            ("gwf1", "mvr_m", "gwf-mvr"),
            ("exg12", "mvr_e", "gwf-mvr"),
        ],
    )
    conn.executemany(
        "INSERT INTO pkg_option VALUES (?, ?, ?, ?)",
        [
            ("gwf1", "wel1", "mover", "true"),
            ("gwf2", "lak1", "mover", "true"),
            ("gwf1", "mvr_m", "modelnames", "true"),  # unexpected on model-owned MVR
            # mvr_e on exg12 is missing modelnames
        ],
    )
    conn.execute("INSERT INTO pkg_dim VALUES (?, ?, ?, ?)", ("gwf1", "wel1", "maxbound", 2))
    conn.execute("INSERT INTO role_key VALUES (?, ?, ?, ?)", ("gwf2", "lak1", "mover_receiver", 1))
    conn.executemany(
        "INSERT INTO mvr_pkg VALUES (?, ?, ?, ?)",
        [
            ("exg12", "mvr_e", "gwf3", "wel1"),  # gwf3 not in exg12
            ("exg12", "mvr_e", "gwf1", "missing_p"),  # unknown pkg
            ("exg12", "mvr_e", "gwf1", "drn1"),  # lacks MOVER option
        ],
    )
    conn.executemany(
        "INSERT INTO mvr_period VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("exg12", "mvr_e", 1, "gwf3", "wel1", 1, "gwf2", "lak1", 1),  # invalid model
            # bad provider & receiver roles
            ("exg12", "mvr_e", 1, "gwf1", "chd1", 1, "gwf1", "wel1", 1),
            ("exg12", "mvr_e", 1, "gwf1", "wel1", 0, "gwf2", "lak1", 1),  # bound id < 1
            ("exg12", "mvr_e", 1, "gwf1", "wel1", 99, "gwf2", "lak1", 88),  # out-of-range keys
            ("exg12", "mvr_e", 1, "gwf2", "lak1", 1, "gwf2", "lak1", 1),  # self-move
        ],
    )

    violations = evaluate_constraints(conn)
    fired = {v.rule for v in violations}
    assert {
        "err_mvr_invalid_model",
        "err_mvr_unknown_package",
        "err_mvr_not_mover",
        "err_mvr_period_invalid_model",
        "err_mvr_provider_not_role",
        "err_mvr_receiver_not_role",
        "err_mvr_bad_provider_id",
        "err_mvr_bad_receiver_id",
        "err_mvr_self_move",
        "err_mvr_missing_modelnames",
        "err_mvr_unexpected_modelnames",
    }.issubset(fired)

    bad_providers = {
        (v.values["p"], v.values["id1"]) for v in violations if v.rule == "err_mvr_bad_provider_id"
    }
    assert bad_providers == {("wel1", 0), ("wel1", 99), ("lak1", 1)}


def test_ssm_spc_spca_and_no_advanced_transport(
    logical_spec: LogicalSpec,
    file_specs: Mf6FileSpecs,
) -> None:
    conn = create_constraint_db(logical_spec, file_specs)
    conn.executemany(
        "INSERT INTO model VALUES (?, ?, ?)",
        [("gwf1", "gwf-nam", "gwf-dis"), ("gwt1", "gwt-nam", "gwt-dis")],
    )
    conn.execute("INSERT INTO exchange VALUES (?, ?, ?, ?)", ("exg1", "exg-gwfgwt", "gwf1", "gwt1"))
    conn.executemany(
        "INSERT INTO package VALUES (?, ?, ?)",
        [
            ("gwf1", "dis", "gwf-dis"),
            ("gwf1", "wel1", "gwf-wel"),
            ("gwf1", "rch1", "gwf-rcha"),
            ("gwf1", "lak1", "gwf-lak"),
            ("gwf1", "sfr1", "gwf-sfr"),
            ("gwt1", "dis", "gwt-dis"),
            ("gwt1", "ssm1", "gwt-ssm"),
            ("gwt1", "lak1", "gwt-lkt"),  # APT paired with lak1 by default name
        ],
    )
    conn.execute("INSERT INTO pkg_dim VALUES (?, ?, ?, ?)", ("gwf1", "wel1", "maxbound", 5))
    conn.execute("INSERT INTO pkg_aux VALUES (?, ?, ?)", ("gwf1", "wel1", "conc"))
    conn.execute("INSERT INTO role_key VALUES (?, ?, ?, ?)", ("gwf1", "sfr1", "bound", 1))

    # Bad SSM source (unknown pkg, unknown aux) + duplicate across sources/fileinput
    conn.executemany(
        "INSERT INTO ssm_source VALUES (?, ?, ?, ?, ?)",
        [
            ("gwt1", "ssm1", "missing_pkg", "aux", "conc"),
            ("gwt1", "ssm1", "wel1", "aux", "missing_aux"),
        ],
    )
    conn.executemany(
        "INSERT INTO ssm_fileinput VALUES (?, ?, ?, ?)",
        [
            ("gwt1", "ssm1", "wel1", "spc_wel"),  # duplicates wel1 in ssm_source
            ("gwt1", "ssm1", "rch1", "spc_rch_list"),
            ("gwt1", "ssm1", "wel1", "spca_wel"),
            ("gwt1", "ssm1", "sfr1", "spc_sfr"),
            ("gwt1", "ssm1", "lak1", "spc_lak_ignored"),
        ],
    )
    conn.executemany(
        "INSERT INTO spc VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("spc_wel", "ssm1", "gwt1", "utl-spc", "wel1", 0, 2),  # maxbound 2 < 5
            ("spc_rch_list", "ssm1", "gwt1", "utl-spc", "rch1", 0, 10),  # list SPC on RCHA
            ("spca_wel", "ssm1", "gwt1", "utl-spca", "wel1", 0, 10),  # array SPCA on WEL
            ("spc_sfr", "ssm1", "gwt1", "utl-spc", "sfr1", 0, 1),  # path-based bound role
            # Paired with APT gwt-lkt -> MF6 ignores SPC, so bad bndno must NOT fire!
            ("spc_lak_ignored", "ssm1", "gwt1", "utl-spc", "lak1", 0, 1),
        ],
    )
    conn.executemany(
        "INSERT INTO spc_entry VALUES (?, ?, ?)",
        [
            ("spc_wel", 1, 0),  # bound id < 1 on wel1
            ("spc_wel", 1, 99),  # bound id > maxbound on wel1
            ("spc_sfr", 1, 2),  # missing explicit role_key on sfr1
            ("spc_lak_ignored", 1, 999),  # must NOT fire because lak1 is apt_paired
        ],
    )

    violations = evaluate_constraints(conn)
    fired = {v.rule for v in violations}
    assert {
        "err_ssm_unknown_flow_package",
        "err_ssm_unknown_aux",
        "err_ssm_duplicate_source_fileinput",
        "err_spc_on_layer_array",
        "err_spca_not_layer_array",
        "err_spc_bad_bound",
        "err_spc_maxbound_too_small",
    }.issubset(fired)

    bad_bound_spcs = {
        (v.values["spc_id"], v.values["bndno"]) for v in violations if v.rule == "err_spc_bad_bound"
    }
    assert bad_bound_spcs == {("spc_wel", 0), ("spc_wel", 99), ("spc_sfr", 2)}


def test_obs_dispatch_and_boundnames_violations(
    logical_spec: LogicalSpec,
    file_specs: Mf6FileSpecs,
) -> None:
    conn = create_constraint_db(logical_spec, file_specs)
    conn.execute("INSERT INTO model VALUES (?, ?, ?)", ("gwf1", "gwf-nam", "gwf-dis"))
    conn.executemany(
        "INSERT INTO package VALUES (?, ?, ?)",
        [
            ("gwf1", "npf1", "gwf-npf"),  # not observable
            ("gwf1", "wel1", "gwf-wel"),  # boundnames OFF
            ("gwf1", "wel2", "gwf-wel"),  # boundnames ON
            ("gwf1", "chdg1", "gwf-chdg"),  # grid array: no boundname form allowed
            ("gwf1", "lak1", "gwf-lak"),  # lak obs requires id2 when id is integer
        ],
    )
    conn.execute(
        "INSERT INTO pkg_option VALUES (?, ?, ?, ?)",
        ("gwf1", "wel2", "boundnames", "true"),
    )
    conn.execute("INSERT INTO pkg_boundname VALUES (?, ?, ?)", ("gwf1", "wel2", "known_well"))

    conn.executemany(
        "INSERT INTO obs_entry VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("gwf1", "npf1", "gwf-npf", "head", "cellid", "1", "none", ""),
            ("gwf1", "wel1", "gwf-wel", "not-a-type", "cellid", "1", "none", ""),
            ("gwf1", "wel1", "gwf-wel", "wel", "boundname", "w1", "none", ""),  # BOUNDNAMES off
            ("gwf1", "wel2", "gwf-wel", "wel", "boundname", "unknown_well", "none", ""),
            ("gwf1", "chdg1", "gwf-chdg", "chd", "boundname", "b1", "none", ""),  # invalid form
            ("gwf1", "lak1", "gwf-lak", "lak", "integer", "1", "none", ""),  # missing id2
        ],
    )

    violations = evaluate_constraints(conn)
    fired = {v.rule for v in violations}
    assert {
        "err_obs_unobservable_target",
        "err_obs_unknown_type",
        "err_obs_invalid_form",
        "err_obs_boundname_without_option",
        "err_obs_unknown_boundname",
    }.issubset(fired)

    invalid_forms = {
        (v.values["target"], v.values["obstype"])
        for v in violations
        if v.rule == "err_obs_invalid_form"
    }
    assert ("chdg1", "chd") in invalid_forms
    assert ("lak1", "lak") in invalid_forms


def test_coherence_cooccurrence_structural_and_recursive_sfr_cycle(
    logical_spec: LogicalSpec,
    file_specs: Mf6FileSpecs,
) -> None:
    conn = create_constraint_db(logical_spec, file_specs)
    conn.executemany(
        "INSERT INTO model VALUES (?, ?, ?)",
        [
            ("gwf1", "gwf-nam", "gwf-disu"),
            ("gwf2", "gwf-nam", "gwf-dis"),
            ("gwt1", "gwt-nam", "gwt-disu"),
            ("olf1", "olf-nam", "olf-dis2d"),
        ],
    )
    conn.execute("INSERT INTO exchange VALUES (?, ?, ?, ?)", ("exg1", "exg-gwfgwt", "gwf1", "gwt1"))
    conn.executemany(
        "INSERT INTO package VALUES (?, ?, ?)",
        [
            ("gwf1", "npf1", "gwf-npf"),
            ("gwf1", "gnc1", "gwf-gnc"),
            ("gwf1", "lak1", "gwf-lak"),
            ("gwf1", "buy1", "gwf-buy"),
            ("gwf1", "sfr1", "gwf-sfr"),
            ("gwf1", "mvr1", "gwf-mvr"),
            ("gwf1", "rch1", "gwf-rcha"),  # array input on DISU
            ("gwf1", "wel1", "gwf-wel"),
            ("gwf2", "npf2", "gwf-npf"),  # PERCHED + DEV_NO_NEWTON with model NEWTON (valid)
            ("gwt1", "lkt1", "gwt-lkt"),  # looks for flow pkg "lkt1" (missing!)
            # gwt1 missing MVT despite gwf1 having MVR; olf1 missing DFW; all missing DIS
        ],
    )
    conn.executemany(
        "INSERT INTO pkg_option VALUES (?, ?, ?, ?)",
        [
            ("gwf1", "gwf1", "newton", "true"),
            ("gwf1", "npf1", "perched", "true"),
            ("gwf1", "npf1", "xt3d", "true"),
            ("gwf1", "npf1", "alternative_cell_averaging", "logarithmic"),
            ("gwf2", "gwf2", "newton", "true"),
            ("gwf2", "npf2", "perched", "true"),
            ("gwf2", "npf2", "dev_no_newton", "true"),
            ("gwf1", "lak1", "implicit", "true"),
            ("gwf1", "sfr1", "ats_courant", "true"),  # missing storage
            ("gwf1", "sfr1", "unit_conversion", "1.0"),
            ("gwf1", "sfr1", "length_conversion", "3.28084"),
            ("gwf1", "wel1", "auxmultname", "missing_aux"),
        ],
    )
    # SFR directed cycle 1 -> 2 -> 3 -> 1, plus one non-reciprocal edge 3 -> 4
    conn.executemany(
        "INSERT INTO sfr_conn VALUES (?, ?, ?, ?, ?)",
        [
            ("gwf1", "sfr1", 1, 2, "downstream"),
            ("gwf1", "sfr1", 2, 1, "upstream"),
            ("gwf1", "sfr1", 2, 3, "downstream"),
            ("gwf1", "sfr1", 3, 2, "upstream"),
            ("gwf1", "sfr1", 3, 1, "downstream"),
            ("gwf1", "sfr1", 1, 3, "upstream"),
            ("gwf1", "sfr1", 3, 4, "downstream"),  # missing reciprocal (4, 3, upstream)
        ],
    )

    violations = evaluate_constraints(conn)
    fired = {v.rule for v in violations}
    assert {
        "err_npf_newton_perched",
        "err_npf_alt_avg_xt3d",
        "err_sfr_ats_courant_no_storage",
        "err_sfr_unit_and_length_time_conv",
        "err_auxmultname_missing_aux",
        "err_model_missing_dis",
        "err_mvr_requires_mvt",
        "err_apt_missing_flow_pkg",
        "err_xt3d_with_gnc",
        "err_lak_implicit_with_buy",
        "err_olf_missing_dfw",
        "err_array_input_disu",
        "err_sfr_conn_not_reciprocal",
        "warn_sfr_cycle",
    }.issubset(fired)

    perched_models = {v.values["m"] for v in violations if v.rule == "err_npf_newton_perched"}
    assert perched_models == {"gwf1"}

    cycle_warns = [v for v in violations if v.rule == "warn_sfr_cycle"]
    assert all(v.severity == "warning" for v in cycle_warns)
    assert {v.values["r"] for v in cycle_warns} == {1, 2, 3}


def test_validate_constraints_catches_broken_views_and_metadata() -> None:
    base = load_constraints_sql()

    # Broken SQL view (typo in table/column name) caught by SELECT * ... LIMIT 0
    bad_view = base + "\nCREATE VIEW err_broken AS SELECT nope FROM missing_table;\n"
    checks = {i.check for i in validate_constraints(bad_view)}
    assert "sql_view" in checks
    assert "rule_meta_missing" in checks

    # Bad placeholder in rule_meta message
    bad_placeholder = (
        base
        + "\nCREATE VIEW err_ph AS SELECT name AS m FROM model;\n"
        + "INSERT INTO rule_meta VALUES ('err_ph', 'error', 'reference', 'Bad {typo}');\n"
    )
    issues = validate_constraints(bad_placeholder)
    assert any(i.check == "rule_meta_placeholder" and "{typo}" in i.message for i in issues)

    # Orphan rule_meta entry and mismatched severity
    bad_meta = (
        base
        + "\nCREATE VIEW warn_sev AS SELECT name AS m FROM model;\n"
        + "INSERT INTO rule_meta VALUES ('warn_sev', 'error', 'structural', 'Model {m}');\n"
        + "INSERT INTO rule_meta VALUES ('err_orphan', 'error', 'reference', 'Missing view');\n"
    )
    checks = {i.check for i in validate_constraints(bad_meta)}
    assert {"rule_meta_severity", "rule_meta_orphan"} <= checks

    with pytest.raises(ValueError, match="Constraint validation failed"):
        check_constraints_strict(bad_meta)


@pytest.mark.parametrize(
    "old, new, check",
    [
        ("perched.option = 'perched'", "perched.option = 'perchd'", "sql_option"),
        ("npf.package_type = 'gwf-npf'", "npf.package_type = 'gwf-nfp'", "sql_component"),
        ("IN ('gwf-rcha', 'gwf-evta')", "IN ('gwf-rcha', 'gwf-evtx')", "sql_component"),
    ],
)
def test_validate_constraints_catches_unknown_names(
    logical_spec: LogicalSpec, file_specs: Mf6FileSpecs, old: str, new: str, check: str
) -> None:
    sql = load_constraints_sql()
    assert old in sql
    issues = validate_constraints(
        sql.replace(old, new), logical=logical_spec, file_specs=file_specs
    )
    assert [i.check for i in issues] == [check]
