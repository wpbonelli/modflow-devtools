"""Tests for the logical specification (``modflow_devtools.spec.logical``) and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from modflow_devtools.dfns.schema import Dfns
from modflow_devtools.spec import (
    LogicalSpec,
    Mf6FileSpecs,
    check_logical_strict,
    convert_dfns,
    load_logical,
    validate_logical,
)
from modflow_devtools.spec.formats.mf6_files import (
    Block,
    File,
    Keyword,
    List,
    Package,
    Record,
    String,
)
from modflow_devtools.spec.formats.mf6_files import (
    Simulation as FileSimulation,
)
from modflow_devtools.spec.logical import (
    Entity,
    Option,
    Options,
    Role,
    RoleImplementation,
    Roles,
    Simulation,
    Variant,
    infer_entity,
)

SNAPSHOT_V2_DEV3 = Path(__file__).parents[1] / "dfns" / "__snapshots__" / "v2.0.0.dev3"


@pytest.fixture(scope="module")
def logical_spec() -> LogicalSpec:
    return load_logical()


@pytest.fixture(scope="module")
def file_specs() -> Mf6FileSpecs:
    return convert_dfns(Dfns.load(SNAPSHOT_V2_DEV3))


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


def test_validate_logical_against_v2_dev3_snapshots(
    logical_spec: LogicalSpec, file_specs: Mf6FileSpecs
):
    issues = validate_logical(logical_spec, file_specs)
    assert issues == []
    check_logical_strict(logical_spec, file_specs)


def test_logical_queries_across_corpus(logical_spec: LogicalSpec, file_specs: Mf6FileSpecs):
    # Alternate-encoding variants point to their canonical base component.
    assert logical_spec.base_component("gwf-rch") is None
    assert logical_spec.base_component("gwf-rcha") == "gwf-rch"
    assert logical_spec.variant_family("gwf-rcha") == {"gwf-rch", "gwf-rcha"}
    assert logical_spec.variant_family("gwf-rch") == {"gwf-rch", "gwf-rcha"}
    assert logical_spec.classify_option("gwf-rcha", "readasarrays").label == "layout"
    assert "layer_array_bound" in logical_spec.roles.roles_for("gwf-rcha")
    assert "bound" in logical_spec.roles.roles_for("gwf-rch")
    assert "bound" not in logical_spec.roles.roles_for("gwf-rcha")

    assert logical_spec.base_component("utl-spc") is None
    assert logical_spec.base_component("utl-spca") == "utl-spc"
    assert infer_entity(file_specs.components["utl-spc"]) == "spc"
    assert infer_entity(file_specs.components["utl-spca"]) == "spc"

    # Mixed option stays isolated to CSUB HEAD_BASED.
    mixed = {
        cname: [
            oname
            for oname in opt_block.fields
            if logical_spec.classify_option(cname, oname).label == "mixed"
        ]
        for cname, comp in file_specs.components.items()
        if (opt_block := (comp.blocks or {}).get("options")) is not None
    }
    assert {k: v for k, v in mixed.items() if v} == {"gwf-csub": ["head_based"]}

    # Entity inference across component kinds.
    assert infer_entity(file_specs.components["gwf-ic"]) == "package"
    assert infer_entity(file_specs.components["sim-nam"]) == "simulation"
    assert infer_entity(file_specs.components["sim-tdis"]) == "tdis"
    assert infer_entity(file_specs.components["gwf-nam"]) == "model"
    assert infer_entity(file_specs.components["exg-gwfgwf"]) == "exchange"
    assert infer_entity(file_specs.components["sln-ims"]) == "solution"
    assert infer_entity(file_specs.components["utl-laktab"]) == "table"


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
    specs = Mf6FileSpecs(components={"gwf-foo": pkg})
    issues = validate_logical(spec, specs)
    assert len(issues) == 1
    assert issues[0].check == "option_coverage"
    with pytest.raises(ValueError, match="unknown_opt"):
        check_logical_strict(spec, specs)


def test_validate_logical_detects_unknown_option_component():
    sim = Simulation(entities={"package": Entity()})
    roles = Roles(roles={})
    opts = Options(components={"gwf-missing": {"foo": Option(label="logical")}})
    spec = LogicalSpec(simulation=sim, roles=roles, options=opts)
    specs = Mf6FileSpecs(components={"gwf-foo": Package(name="gwf-foo")})
    issues = validate_logical(spec, specs)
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

    exg_file = File(
        name="exgfile",
        direction="in",
        mode_keyword=False,
        component="exchange",
        hosts={
            "model1": "exgmnamea",
            "undeclared_attr": "exgmnamea",
        },
    )
    sim_nam = FileSimulation(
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
    specs = Mf6FileSpecs(components={"sim-nam": sim_nam, "exg-foo": exg})

    issues = validate_logical(spec, specs)
    checks = {i.check for i in issues}
    assert "role_gate" in checks
    assert "role_bound" in checks
    assert "hosts_entity_attr" in checks
