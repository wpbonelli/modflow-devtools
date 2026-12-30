"""Tests for the logical specification (``modflow_devtools.spec.logical``) and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from modflow_devtools.dfns.schema import (
    Block,
    Dfns,
    File,
    Keyword,
    List,
    Package,
    Record,
    String,
)
from modflow_devtools.dfns.schema import Simulation as DfnSimulation
from modflow_devtools.spec import (
    Entity,
    LogicalSpec,
    Option,
    Options,
    Role,
    RoleImplementation,
    Roles,
    Simulation,
    Variant,
    check_logical_strict,
    load_logical,
    validate_logical,
)

SNAPSHOT_V2_DEV3 = Path(__file__).parents[1] / "dfns" / "__snapshots__" / "v2.0.0.dev3"


@pytest.fixture(scope="module")
def logical_spec() -> LogicalSpec:
    return load_logical()


@pytest.fixture(scope="module")
def snapshot_dfns() -> Dfns:
    return Dfns.load(SNAPSHOT_V2_DEV3)


def test_load_packaged_logical_spec(logical_spec: LogicalSpec):
    assert "simulation" in logical_spec.simulation.entities
    assert "exchange" in logical_spec.simulation.entities
    assert {"model1", "model2"} <= logical_spec.simulation.entities["exchange"].hosted_fields()
    assert {"mover_provider", "mover_receiver", "bound", "layer_array_bound"} == set(
        logical_spec.roles.roles
    )
    assert len(logical_spec.options.common) >= 25
    assert len(logical_spec.options.components) >= 60
    assert len(logical_spec.simulation.variants) == 8


def test_validate_logical_against_v2_dev3_snapshots(logical_spec: LogicalSpec, snapshot_dfns: Dfns):
    issues = validate_logical(logical_spec, snapshot_dfns)
    assert issues == []
    check_logical_strict(logical_spec, snapshot_dfns)


def test_resolve_all_snapshot_components(logical_spec: LogicalSpec, snapshot_dfns: Dfns):
    resolved = logical_spec.resolve(snapshot_dfns)
    assert set(resolved) == set(snapshot_dfns.components)

    # Alternate-encoding variants point to their canonical base component.
    assert resolved["gwf-rch"].variant_of is None
    assert resolved["gwf-rcha"].variant_of == "gwf-rch"
    assert logical_spec.variant_family("gwf-rcha") == {"gwf-rch", "gwf-rcha"}
    assert logical_spec.variant_family("gwf-rch") == {"gwf-rch", "gwf-rcha"}
    assert "readasarrays" in resolved["gwf-rcha"].layout_options
    assert "layer_array_bound" in resolved["gwf-rcha"].roles
    assert "bound" in resolved["gwf-rch"].roles
    assert "bound" not in resolved["gwf-rcha"].roles

    assert resolved["utl-spc"].variant_of is None
    assert resolved["utl-spca"].variant_of == "utl-spc"
    assert resolved["utl-spc"].entity == "spc"
    assert resolved["utl-spca"].entity == "spc"

    # Mixed option stays isolated to CSUB HEAD_BASED.
    mixed = {n: r.mixed_options for n, r in resolved.items() if r.mixed_options}
    assert mixed == {"gwf-csub": ["head_based"]}

    # Non-variant components have variant_of = None.
    assert resolved["gwf-ic"].variant_of is None
    assert resolved["gwf-ic"].entity == "package"
    assert resolved["sim-nam"].entity == "simulation"
    assert resolved["sim-tdis"].entity == "tdis"
    assert resolved["gwf-nam"].entity == "model"
    assert resolved["exg-gwfgwf"].entity == "exchange"
    assert resolved["sln-ims"].entity == "solution"
    assert resolved["utl-laktab"].entity == "table"


def test_simulation_rejects_unknown_owner_arrow_and_bad_variants():
    with pytest.raises(ValidationError, match="owner"):
        Simulation(
            entities={"child": Entity(owner="missing")},
        )
    with pytest.raises(ValidationError, match="unknown entity"):
        Simulation(
            entities={"exg": Entity(arrows={"model1": "nonexistent"})},
        )
    with pytest.raises(ValidationError, match="itself"):
        Simulation(
            entities={"package": Entity()},
            variants={"gwf-rcha": Variant(base="gwf-rcha", option="readasarrays")},
        )
    with pytest.raises(ValidationError, match="cannot itself be a variant"):
        Simulation(
            entities={"package": Entity()},
            variants={
                "gwf-rcha": Variant(base="gwf-rch", option="readasarrays"),
                "gwf-rchb": Variant(base="gwf-rcha", option="readasarrays"),
            },
        )


def test_role_implementation_validation():
    assert RoleImplementation(path="packagedata.ifno").path == "packagedata.ifno"
    assert RoleImplementation(bound="maxbound").bound == "maxbound"
    assert RoleImplementation(kind="ncpl").kind == "ncpl"

    with pytest.raises(ValidationError, match="exactly one"):
        RoleImplementation()
    with pytest.raises(ValidationError, match="exactly one"):
        RoleImplementation(path="packagedata.ifno", bound="maxbound")
    with pytest.raises(ValidationError, match=r"block\.field"):
        RoleImplementation(path="not_a_path")


def test_option_stage_validation():
    with pytest.raises(ValidationError, match="run"):
        Option(label="layout", stage="run")

    cat = Options(
        common={"save_flows": Option(label="directive")},
        components={
            "gwf-wel": {"auto_flow_reduce": Option(label="logical")},
            "gwf-foo": {"save_flows": Option(label="logical")},
        },
    )
    assert cat.classify("save_flows", "gwf-wel").label == "directive"
    assert cat.classify("auto_flow_reduce", "gwf-wel").label == "logical"
    assert cat.classify("auto_flow_reduce", "gwf-welg", base="gwf-wel").label == "logical"
    assert cat.classify("save_flows", "gwf-foo").label == "logical"

    with pytest.raises(ValidationError, match="duplicates common entry"):
        Options(
            common={"save_flows": Option(label="directive")},
            components={"gwf-wel": {"save_flows": Option(label="directive")}},
        )


def test_logical_spec_rejects_non_layout_variant_option():
    sim = Simulation(
        entities={"package": Entity()},
        variants={"gwf-rcha": Variant(base="gwf-rch", option="save_flows")},
    )
    roles = Roles(roles={})
    opts = Options(common={"save_flows": Option(label="directive")})

    with pytest.raises(ValidationError, match="expected 'layout' or 'mixed'"):
        LogicalSpec(simulation=sim, roles=roles, options=opts)


def test_validate_logical_detects_unmapped_option():
    sim = Simulation(entities={"package": Entity()})
    roles = Roles(roles={})
    opts = Options()
    spec = LogicalSpec(simulation=sim, roles=roles, options=opts)

    pkg = Package(
        name="gwf-foo",
        blocks={
            "options": Block(
                name="options",
                fields={"unknown_opt": Keyword(name="unknown_opt")},
            )
        },
    )
    dfns = Dfns(components={"gwf-foo": pkg})
    issues = validate_logical(spec, dfns)
    assert len(issues) == 1
    assert issues[0].check == "option_coverage"
    with pytest.raises(ValueError, match="unknown_opt"):
        check_logical_strict(spec, dfns)


def test_validate_logical_detects_unknown_option_component():
    sim = Simulation(entities={"package": Entity()})
    roles = Roles(roles={})
    opts = Options(components={"gwf-missing": {"foo": Option(label="logical")}})
    spec = LogicalSpec(simulation=sim, roles=roles, options=opts)
    dfns = Dfns(components={"gwf-foo": Package(name="gwf-foo")})
    issues = validate_logical(spec, dfns)
    assert [i.check for i in issues] == ["option_component"]


def test_validate_logical_detects_bad_role_and_hosts():
    sim = Simulation(
        entities={
            "simulation": Entity(singleton=True),
            "exchange": Entity(
                owner="simulation",
                arrows={"model1": "model", "model2": "model"},
            ),
            "model": Entity(owner="simulation", key="name"),
        }
    )
    opts = Options(common={"mover": Option(label="logical")})
    roles = Roles(
        roles={
            "mover_provider": Role(
                key_kind="index",
                gate_option="mover",
                implementations={"exg-foo": RoleImplementation(bound="missing_dim")},
            )
        }
    )
    spec = LogicalSpec(simulation=sim, roles=roles, options=opts)

    # Simulate a Phase 2 File field carrying `hosts` with one valid and two broken mappings.
    exg_file = File(
        name="exgfile",
        direction="in",
        mode_keyword=False,
        component="exchange",
    )
    object.__setattr__(
        exg_file,
        "hosts",
        {
            "model1": "exgmnamea",
            "model2": "missing_sibling",
            "undeclared_attr": "exgmnamea",
        },
    )
    sim_nam = DfnSimulation(
        name="sim-nam",
        blocks={
            "exchanges": Block(
                name="exchanges",
                fields={
                    "exchanges": List(
                        name="exchanges",
                        item=Record(
                            name="exchanges",
                            fields={
                                "exgfile": exg_file,
                                "exgmnamea": String(name="exgmnamea"),
                            },
                        ),
                    )
                },
            )
        },
    )
    exg = Package(name="exg-foo", parent="sim-nam", subtype="exchange")
    dfns = Dfns(components={"sim-nam": sim_nam, "exg-foo": exg})

    issues = validate_logical(spec, dfns)
    checks = {i.check for i in issues}
    assert "role_gate" in checks
    assert "role_bound" in checks
    assert "hosts_sibling" in checks
    assert "hosts_entity_attr" in checks
