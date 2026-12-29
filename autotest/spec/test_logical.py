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
    Simulation,
    String,
)
from modflow_devtools.spec import (
    ConceptSpec,
    EntitySpec,
    LayoutOptionLens,
    LogicalSpec,
    OptionCatalog,
    OptionOverride,
    OptionSpec,
    RoleCatalog,
    RoleImpl,
    RoleSpec,
    SimulationGraph,
    VariantLens,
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
    assert {"mover_provider", "mover_receiver", "bound", "layer_array_bound", "observable"} == set(
        logical_spec.roles.roles
    )
    assert len(logical_spec.options.options) >= 246
    assert 15 <= len(logical_spec.concepts) <= 25


def test_validate_logical_against_v2_dev3_snapshots(logical_spec: LogicalSpec, snapshot_dfns: Dfns):
    issues = validate_logical(logical_spec, snapshot_dfns)
    assert issues == []
    check_logical_strict(logical_spec, snapshot_dfns)


def test_resolve_all_snapshot_components(logical_spec: LogicalSpec, snapshot_dfns: Dfns):
    resolved = logical_spec.resolve(snapshot_dfns)
    assert set(resolved) == set(snapshot_dfns.components)

    # Variant families map to one shared logical concept.
    assert resolved["gwf-rch"].concept == "recharge"
    assert resolved["gwf-rcha"].concept == "recharge"
    assert "readasarrays" in resolved["gwf-rcha"].layout_options
    assert "layer_array_bound" in resolved["gwf-rcha"].roles
    assert "bound" in resolved["gwf-rch"].roles
    assert "bound" not in resolved["gwf-rcha"].roles

    assert resolved["utl-spc"].concept == "spc"
    assert resolved["utl-spca"].concept == "spc"
    assert resolved["utl-spc"].entity == "spc"
    assert resolved["utl-spca"].entity == "spc"

    # Mixed option stays isolated to CSUB HEAD_BASED.
    mixed = {n: r.mixed_options for n, r in resolved.items() if r.mixed_options}
    assert mixed == {"gwf-csub": ["head_based"]}

    # 1:1 projected components carry no concept override.
    assert resolved["gwf-ic"].concept is None
    assert resolved["gwf-ic"].entity == "package"
    assert resolved["sim-nam"].entity == "simulation"
    assert resolved["sim-tdis"].entity == "tdis"
    assert resolved["gwf-nam"].entity == "model"
    assert resolved["exg-gwfgwf"].entity == "exchange"
    assert resolved["sln-ims"].entity == "solution"
    assert resolved["utl-laktab"].entity == "table"


def test_all_layout_and_mixed_options_accounted_for(logical_spec: LogicalSpec, snapshot_dfns: Dfns):
    covered = {
        lens.option for concept in logical_spec.concepts.values() for lens in concept.layout_lenses
    }
    # nc_filerecord is a pure external-storage syntactic option on model name files.
    covered.add("nc_filerecord")

    seen_layout_or_mixed: set[str] = set()
    for comp in snapshot_dfns.components.values():
        opt_block = (comp.blocks or {}).get("options")
        if opt_block is None:
            continue
        for opt_name in opt_block.fields:
            spec = logical_spec.options.classify(opt_name, comp.name)
            if spec.label in ("layout", "mixed"):
                seen_layout_or_mixed.add(opt_name)

    assert seen_layout_or_mixed - covered == set()


def test_simulation_graph_rejects_unknown_owner_and_arrow():
    with pytest.raises(ValidationError, match="owner"):
        SimulationGraph(
            entities={"child": EntitySpec(owner="missing")},
        )
    with pytest.raises(ValidationError, match="unknown entity"):
        SimulationGraph(
            entities={"exg": EntitySpec(arrows={"model1": "nonexistent"})},
        )


def test_role_impl_validation():
    assert RoleImpl(path="packagedata.ifno").path == "packagedata.ifno"
    assert RoleImpl(bound="maxbound").bound == "maxbound"
    assert RoleImpl(kind="ncpl").kind == "ncpl"

    with pytest.raises(ValidationError, match="exactly one"):
        RoleImpl()
    with pytest.raises(ValidationError, match="exactly one"):
        RoleImpl(path="packagedata.ifno", bound="maxbound")
    with pytest.raises(ValidationError, match=r"block\.field"):
        RoleImpl(path="not_a_path")


def test_option_spec_stage_and_override():
    with pytest.raises(ValidationError, match="run"):
        OptionSpec(label="layout", stage="run")

    cat = OptionCatalog(
        options={
            "foo": OptionSpec(
                label="logical",
                overrides={"gwf-wel": OptionOverride(label="layout", stage="edit")},
            )
        }
    )
    assert cat.classify("foo").label == "logical"
    assert cat.classify("foo", "gwf-chd").label == "logical"
    assert cat.classify("foo", "gwf-wel").label == "layout"
    assert cat.classify("foo", "gwf-wel").stage == "edit"


def test_logical_spec_rejects_duplicate_concept_claim_and_non_layout_lens():
    sim = SimulationGraph(entities={"package": EntitySpec()})
    roles = RoleCatalog(roles={})
    opts = OptionCatalog(options={"save_flows": OptionSpec(label="directive")})

    with pytest.raises(ValidationError, match="claimed by both"):
        LogicalSpec(
            simulation=sim,
            roles=roles,
            options=opts,
            concepts={
                "a": ConceptSpec(name="a", entity="package", variants=[VariantLens(component="p")]),
                "b": ConceptSpec(name="b", entity="package", variants=[VariantLens(component="p")]),
            },
        )

    with pytest.raises(ValidationError, match="expected 'layout' or 'mixed'"):
        LogicalSpec(
            simulation=sim,
            roles=roles,
            options=opts,
            concepts={
                "a": ConceptSpec(
                    name="a",
                    entity="package",
                    variants=[VariantLens(component="p")],
                    layout_lenses=[LayoutOptionLens(option="save_flows", lens_kind="syntactic")],
                )
            },
        )


def test_validate_logical_detects_unmapped_option():
    sim = SimulationGraph(entities={"package": EntitySpec()})
    roles = RoleCatalog(roles={})
    opts = OptionCatalog(options={})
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


def test_validate_logical_detects_bad_role_and_hosts():
    sim = SimulationGraph(
        entities={
            "simulation": EntitySpec(singleton=True),
            "exchange": EntitySpec(
                owner="simulation",
                arrows={"model1": "model", "model2": "model"},
            ),
            "model": EntitySpec(owner="simulation", key="name"),
        }
    )
    opts = OptionCatalog(options={"mover": OptionSpec(label="logical")})
    roles = RoleCatalog(
        roles={
            "mover_provider": RoleSpec(
                key_kind="index",
                gate_option="mover",
                implementations={"exg-foo": RoleImpl(bound="missing_dim")},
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
    sim_nam = Simulation(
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
