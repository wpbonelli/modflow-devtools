"""Tests for the unified MODFLOW 6 specification schema and validation."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from modflow_devtools.dfns.schema import Dfns
from modflow_devtools.spec import (
    Array,
    Block,
    BlockHeader,
    CellID,
    Common,
    File,
    ForeignKey,
    InputDim,
    Integer,
    Keyword,
    List,
    Model,
    Option,
    Package,
    PrimaryKey,
    Record,
    Role,
    RoleImplementation,
    Simulation,
    Spec,
    String,
    Union,
    Variant,
    check_strict,
    common_json_schema,
    component_json_schema,
    convert_dfns,
    load_common,
    validate,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_V2_SNAPSHOTS = _REPO_ROOT / "autotest" / "dfns" / "__snapshots__" / "v2.0.0.dev3"
_SCHEMA_JSON = _REPO_ROOT / "modflow_devtools" / "spec" / "schema.json"
_COMMON_SCHEMA_JSON = _REPO_ROOT / "modflow_devtools" / "spec" / "common.schema.json"


@pytest.fixture(scope="module")
def legacy_dfns() -> Dfns:
    return Dfns.load(_V2_SNAPSHOTS)


@pytest.fixture(scope="module")
def full_spec(legacy_dfns: Dfns) -> Spec:
    return convert_dfns(legacy_dfns)


def test_load_packaged_common() -> None:
    common = load_common()
    assert set(common.roles) == {
        "mover_provider",
        "mover_receiver",
        "bound",
        "layer_array_bound",
    }
    assert len(common.options) >= 25


def test_convert_full_corpus_and_validate(legacy_dfns: Dfns, full_spec: Spec) -> None:
    assert len(full_spec.components) == len(legacy_dfns.components) == 129
    assert len(full_spec.models) == 6
    assert len(full_spec.variants) == 8
    assert validate(full_spec) == []
    check_strict(full_spec)


def test_render_invariance_across_full_corpus(legacy_dfns: Dfns, full_spec: Spec) -> None:
    for name, legacy_comp in sorted(legacy_dfns.components.items()):
        new_comp = full_spec.components[name]
        for devmode in (False, True):
            assert new_comp.render(developmode=devmode) == legacy_comp.render(developmode=devmode)


def test_toml_roundtrip_full_corpus(full_spec: Spec, tmp_path: Path) -> None:
    written = full_spec.dump_dir(tmp_path)
    assert len(written) == len(full_spec.components) + 1
    assert (tmp_path / "common.toml").is_file()
    reloaded = Spec.load(tmp_path)
    assert reloaded == full_spec


def test_schema_json_files_up_to_date() -> None:
    assert _SCHEMA_JSON.is_file()
    assert json.loads(_SCHEMA_JSON.read_text(encoding="utf-8")) == component_json_schema()
    assert _COMMON_SCHEMA_JSON.is_file()
    assert json.loads(_COMMON_SCHEMA_JSON.read_text(encoding="utf-8")) == common_json_schema()


def test_spec_import_emits_only_its_own_warning() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "error",
            "-W",
            "ignore:The modflow_devtools.spec API is experimental:FutureWarning",
            "-c",
            "import modflow_devtools.spec",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_logical_queries_across_corpus(full_spec: Spec) -> None:
    assert full_spec.base_component("gwf-rch") is None
    assert full_spec.base_component("gwf-rcha") == "gwf-rch"
    assert full_spec.variant_family("gwf-rcha") == {"gwf-rch", "gwf-rcha"}
    assert full_spec.variant_family("gwf-rch") == {"gwf-rch", "gwf-rcha"}
    assert full_spec.classify_option("gwf-rcha", "readasarrays").label == "layout"
    assert not full_spec.classify_option("gwf-rcha", "readasarrays").affects_values
    assert full_spec.classify_option("gwf-npf", "k22overk").affects_values
    assert full_spec.classify_option("gwf-rcha", "fixed_cell").label == "logical"
    assert "layer_array_bound" in full_spec.roles_for("gwf-rcha")
    assert "bound" in full_spec.roles_for("gwf-rch")
    assert "bound" not in full_spec.roles_for("gwf-rcha")
    assert set(full_spec.implementations_of("mover_receiver")) == {
        "gwf-lak",
        "gwf-maw",
        "gwf-sfr",
        "gwf-uzf",
    }

    assert full_spec.base_component("utl-spc") is None
    assert full_spec.base_component("utl-spca") == "utl-spc"

    # Mixed option stays isolated to CSUB HEAD_BASED.
    mixed = {
        cname: [
            oname
            for oname in opt_block.fields
            if full_spec.classify_option(cname, oname).label == "mixed"
        ]
        for cname, comp in full_spec.components.items()
        if (opt_block := (comp.blocks or {}).get("options")) is not None
    }
    assert {k: v for k, v in mixed.items() if v} == {"gwf-csub": ["head_based"]}


def test_all_seven_hosted_binding_families(full_spec: Spec) -> None:
    found: dict[tuple[str, str, str], dict[str, str]] = {}

    def walk(cname: str, bname: str, fields: dict) -> None:
        for field in fields.values():
            if isinstance(field, File) and field.hosts is not None:
                found[(cname, bname, field.name)] = field.hosts
            elif isinstance(field, Record):
                walk(cname, bname, field.fields)
            elif isinstance(field, Union):
                walk(cname, bname, field.arms)
            elif isinstance(field, List):
                item = field.item
                walk(cname, bname, item.fields if isinstance(item, Record) else item.arms)

    for cname, comp in full_spec.components.items():
        for bname, block in (comp.blocks or {}).items():
            walk(cname, bname, block.fields)

    expected = {
        ("sim-nam", "models", "mfname"): {"name": "mname"},
        ("sim-nam", "exchanges", "exgfile"): {"model1": "exgmnamea", "model2": "exgmnameb"},
        ("sim-nam", "solutiongroup", "slnfname"): {"models": "slnmnames"},
        ("chf-nam", "packages", "fname"): {"name": "pname"},
        ("gwe-nam", "packages", "fname"): {"name": "pname"},
        ("gwf-nam", "packages", "fname"): {"name": "pname"},
        ("gwt-nam", "packages", "fname"): {"name": "pname"},
        ("olf-nam", "packages", "fname"): {"name": "pname"},
        ("prt-nam", "packages", "fname"): {"name": "pname"},
        ("gwt-ssm", "fileinput", "spc6_filename"): {"flow_package": "pname", "mixed": "mixed"},
        ("gwe-ssm", "fileinput", "spc6_filename"): {"flow_package": "pname", "mixed": "mixed"},
        ("gwf-lak", "tables", "tab6_filename"): {"feature": "ifno"},
        ("gwf-sfr", "crosssections", "tab6_filename"): {"feature": "ifno"},
        ("gwf-sfr", "period", "tab6_filename"): {"feature": "ifno"},
    }
    assert found == expected


def test_two_model_cellids_use_model1_and_model2(full_spec: Spec) -> None:
    two_model_comps: dict[str, set[str]] = {}

    def walk(cname: str, fields: dict) -> None:
        for field in fields.values():
            if isinstance(field, (CellID, Array)) and field.model is not None:
                two_model_comps.setdefault(cname, set()).add(field.model)
            elif isinstance(field, Record):
                walk(cname, field.fields)
            elif isinstance(field, Union):
                walk(cname, field.arms)
            elif isinstance(field, List):
                item = field.item
                walk(cname, item.fields if isinstance(item, Record) else item.arms)

    for cname, comp in full_spec.components.items():
        for block in (comp.blocks or {}).values():
            walk(cname, block.fields)
        if comp.observations:
            walk(cname, comp.observations)

    assert two_model_comps == {
        "exg-chfgwf": {"model1", "model2"},
        "exg-gwegwe": {"model1", "model2"},
        "exg-gwfgwf": {"model1", "model2"},
        "exg-gwtgwt": {"model1", "model2"},
        "exg-olfgwf": {"model1", "model2"},
        "gwf-gnc": {"model1", "model2"},
    }


def test_period_persistence_and_empty_clears(full_spec: Spec) -> None:
    def header_of(cname: str, bname: str) -> BlockHeader:
        comp = full_spec.components[cname]
        assert comp.blocks is not None
        header = comp.blocks[bname].header
        assert header is not None
        return header

    for cname, bname in [
        ("sim-nam", "solutiongroup"),
        ("utl-obs", "continuous"),
        ("utl-tas", "time"),
    ]:
        h = header_of(cname, bname)
        assert (h.persistence, h.empty_clears) == ("none", False)

    for cname in ["gwf-chd", "gwf-wel", "gwf-mvr", "gwf-oc", "prt-prp"]:
        h = header_of(cname, "period")
        assert (h.persistence, h.empty_clears) == ("replace", True)

    for cname in ["gwf-rcha", "gwf-evta", "utl-spca"]:
        h = header_of(cname, "period")
        assert (h.persistence, h.empty_clears) == ("per_array", False)

    for cname in ["gwf-chdg", "gwf-drng", "gwf-ghbg", "gwf-rivg", "gwf-welg"]:
        h = header_of(cname, "period")
        assert (h.persistence, h.empty_clears) == ("per_array", True)

    for cname in ["gwf-sfr", "gwf-lak", "gwf-maw", "gwf-uzf", "gwf-sto", "utl-spc", "utl-tvk"]:
        h = header_of(cname, "period")
        assert (h.persistence, h.empty_clears) == ("per_setting", False)


def test_preserves_developmode_and_local_bound_fks(full_spec: Spec) -> None:
    dev_comps = sorted(n for n, c in full_spec.components.items() if c.developmode)
    assert len(dev_comps) == 29
    assert "chf-nam" in dev_comps
    assert "olf-nam" in dev_comps
    assert "exg-chfgwf" in dev_comps
    assert "exg-olfgwf" in dev_comps

    for exg in ("exg-gwfgwf", "exg-gwtgwt", "exg-gwegwe"):
        obs = full_spec.components[exg].observations
        assert obs is not None
        flow_ja = obs["flow-ja-face"]
        assert isinstance(flow_ja, Union)
        iexg = flow_ja.arms["iexg"]
        assert isinstance(iexg, Integer)
        assert iexg.fk == ForeignKey(bound="nexg")


def test_option_field_placement_and_validation() -> None:
    # affects_values and notes require label.
    with pytest.raises(ValidationError, match="require label"):
        Keyword(name="k22overk", affects_values=True)
    with pytest.raises(ValidationError, match="require label"):
        Keyword(name="k22overk", notes="needs label")

    # Option attributes outside the options block are rejected.
    with pytest.raises(ValidationError, match="top-level fields of the 'options' block"):
        Package(
            name="gwf-bad",
            blocks={
                "griddata": Block(
                    name="griddata",
                    fields={"k": Keyword(name="k", label="logical")},
                )
            },
        )

    # Option attributes on nested subfields inside the options block are rejected.
    with pytest.raises(ValidationError, match="top-level fields of the 'options' block"):
        Package(
            name="gwf-bad",
            blocks={
                "options": Block(
                    name="options",
                    fields={
                        "rec": Record(
                            name="rec",
                            label="logical",
                            fields={"sub": Keyword(name="sub", label="logical")},
                        )
                    },
                )
            },
        )


def test_option_resolution_and_redundancy_validation() -> None:
    common = Common(options={"save_flows": Option(label="directive")})
    base = Package(
        name="gwf-wel",
        blocks={
            "options": Block(
                name="options",
                fields={
                    "save_flows": Keyword(name="save_flows"),
                    "auto_flow_reduce": Keyword(name="auto_flow_reduce", label="logical"),
                },
            )
        },
    )
    variant = Package(
        name="gwf-welg",
        variant=Variant(base="gwf-wel", option="readarraygrid"),
        blocks={
            "options": Block(
                name="options",
                fields={
                    "readarraygrid": Keyword(name="readarraygrid", label="layout"),
                    "auto_flow_reduce": Keyword(name="auto_flow_reduce"),
                },
            )
        },
    )
    override = Package(
        name="gwf-foo",
        blocks={
            "options": Block(
                name="options",
                fields={"save_flows": Keyword(name="save_flows", label="logical")},
            )
        },
    )
    spec = Spec(
        common=common,
        components={"gwf-wel": base, "gwf-welg": variant, "gwf-foo": override},
    )
    assert spec.classify_option("gwf-wel", "save_flows").label == "directive"
    assert spec.classify_option("gwf-wel", "auto_flow_reduce").label == "logical"
    assert spec.classify_option("gwf-welg", "auto_flow_reduce").label == "logical"
    assert spec.classify_option("gwf-foo", "save_flows").label == "logical"
    assert validate(spec) == []

    # Redundant duplicate of common.toml option is flagged.
    dup_pkg = Package(
        name="gwf-dup",
        blocks={
            "options": Block(
                name="options",
                fields={"save_flows": Keyword(name="save_flows", label="directive")},
            )
        },
    )
    issues = validate(Spec(common=common, components={"gwf-dup": dup_pkg}))
    assert [i.check for i in issues] == ["option_redundant"]

    # Unmapped option is flagged.
    unmapped_pkg = Package(
        name="gwf-unmapped",
        blocks={
            "options": Block(
                name="options",
                fields={"unknown_opt": Keyword(name="unknown_opt")},
            )
        },
    )
    issues = validate(Spec(common=Common(), components={"gwf-unmapped": unmapped_pkg}))
    assert [i.check for i in issues] == ["option_coverage"]
    with pytest.raises(ValueError, match="unknown_opt"):
        check_strict(Spec(common=Common(), components={"gwf-unmapped": unmapped_pkg}))


def test_role_implementation_and_variant_validation() -> None:
    assert RoleImplementation(path="packagedata.ifno").path == "packagedata.ifno"
    assert RoleImplementation(bound="maxbound").bound == "maxbound"
    assert RoleImplementation(kind="ncpl").kind == "ncpl"

    with pytest.raises(ValidationError, match="exactly one"):
        RoleImplementation()
    with pytest.raises(ValidationError, match="exactly one"):
        RoleImplementation(path="packagedata.ifno", bound="maxbound")
    with pytest.raises(ValidationError, match=r"block\.field"):
        RoleImplementation(path="not_a_path")

    # Bad variants: self-reference, chained variant, non-layout option.
    common = Common(
        options={
            "readasarrays": Option(label="layout"),
            "save_flows": Option(label="directive"),
        }
    )
    bad_self = Package(
        name="gwf-rcha",
        variant=Variant(base="gwf-rcha", option="save_flows"),
        blocks={
            "options": Block(name="options", fields={"save_flows": Keyword(name="save_flows")})
        },
    )
    issues = validate(Spec(common=common, components={"gwf-rcha": bad_self}))
    assert {i.check for i in issues} == {"variant_base", "variant_option"}

    # Bad role gate and missing bound dim.
    role_common = Common(
        roles={"mover_provider": Role(key_kind="index", gate_option="mover")},
        options={"mover": Option(label="logical")},
    )
    exg = Package(
        name="exg-foo",
        parent="sim-nam",
        subtype="exchange",
        roles={"mover_provider": RoleImplementation(bound="missing_dim")},
    )
    issues = validate(Spec(common=role_common, components={"exg-foo": exg}))
    assert {i.check for i in issues} == {"role_gate", "role_bound"}


def test_rejects_cross_component_fk_and_legacy_attrs() -> None:
    with pytest.raises(ValidationError, match=r"local 'block\.field'"):
        ForeignKey(path="sim-nam.models.mname")

    for extra_kw in ({"key": "bound"}, {"rule": "flow_model"}, {"param": "flow_model"}):
        with pytest.raises(ValidationError):
            ForeignKey.model_validate({"path": "packages.pname", **extra_kw})

    with pytest.raises(ValidationError, match="bound fk takes no scope"):
        ForeignKey(bound="nexg", scope="mname")

    with pytest.raises(ValidationError):
        Package.model_validate({"name": "gwf-chd", "keys": {"bound": "<=maxbound"}})
    with pytest.raises(ValidationError):
        Package.model_validate({"name": "gwf-chd", "params": {}})
    with pytest.raises(ValidationError):
        File.model_validate({"name": "fname", "direction": "in", "args": {"model": "mname"}})
    with pytest.raises(ValidationError):
        BlockHeader.model_validate(
            {
                "field": {"name": "iper", "type": "integer", "tagged": False},
                "fill_forward": True,
            }
        )


def test_rejects_invalid_hosts_cellid_model_persistence_and_shapes() -> None:
    with pytest.raises(ValidationError, match="direction='in'"):
        File(name="out", direction="out", hosts={"name": "pname"})
    with pytest.raises(ValidationError, match="hosts cannot reference"):
        File(name="fname", direction="in", component="package", hosts={"name": "fname"})

    sim = Simulation(
        name="sim-nam",
        blocks={
            "models": Block(
                name="models",
                fields={
                    "models": List(
                        name="models",
                        item=Record(
                            name="models",
                            fields={
                                "mtype": String(name="mtype", tagged=False),
                                "mfname": File(
                                    name="mfname",
                                    direction="in",
                                    tagged=False,
                                    mode_keyword=False,
                                    component="model",
                                    component_ftype="mtype",
                                    hosts={"name": "missing_col"},
                                ),
                            },
                        ),
                    )
                },
            )
        },
    )
    model = Model(name="gwf-nam", parent="sim-nam", ftype="GWF6")
    with pytest.raises(ValidationError, match="unknown sibling 'missing_col'"):
        Spec(components={"sim-nam": sim, "gwf-nam": model})

    with pytest.raises(ValidationError):
        CellID.model_validate({"name": "cellid", "tagged": False, "model": "1"})

    bad_pkg = Package(
        name="gwf-chd",
        parent="gwf-nam",
        blocks={
            "period": Block(
                name="period",
                fields={
                    "spd": List(
                        name="spd",
                        item=Record(
                            name="spd",
                            fields={"cellid": CellID(name="cellid", tagged=False, model="model1")},
                        ),
                    )
                },
            )
        },
    )
    with pytest.raises(ValidationError, match="only valid on exchanges"):
        Spec(components={"gwf-nam": model, "gwf-chd": bad_pkg})

    bad_exg = Package(
        name="exg-gwfgwf",
        parent="sim-nam",
        subtype="exchange",
        blocks={
            "exchangedata": Block(
                name="exchangedata",
                fields={
                    "data": List(
                        name="data",
                        item=Record(
                            name="data",
                            fields={"cellidm1": CellID(name="cellidm1", tagged=False)},
                        ),
                    )
                },
            )
        },
    )
    with pytest.raises(ValidationError, match="exchange's cellid must specify"):
        Spec(components={"exg-gwfgwf": bad_exg})

    with pytest.raises(ValidationError, match="empty_clears=True requires"):
        BlockHeader(
            field=Integer(name="iper", tagged=False, index=True),
            persistence="none",
            empty_clears=True,
        )
    with pytest.raises(ValidationError, match="persistence='per_array' requires at least one"):
        Block(
            name="period",
            fields={"flag": Keyword(name="flag")},
            header=BlockHeader(
                field=Integer(name="iper", tagged=False, index=True),
                persistence="per_array",
            ),
        )
    with pytest.raises(ValidationError, match="persistence='per_setting' requires"):
        Block(
            name="period",
            fields={
                "rows": List(
                    name="rows",
                    item=Record(
                        name="rows",
                        fields={"val": String(name="val", tagged=False)},
                    ),
                )
            },
            header=BlockHeader(
                field=Integer(name="iper", tagged=False, index=True),
                persistence="per_setting",
            ),
        )

    bad_shape_pkg = Package(
        name="gwf-bad",
        dims={"n": InputDim(value="n")},
        blocks={
            "dimensions": Block(name="dimensions", fields={"n": Integer(name="n")}),
            "data": Block(
                name="data",
                fields={
                    "rows": List(
                        name="rows",
                        item=Record(
                            name="rows",
                            fields={
                                "id": Integer(name="id", tagged=False, pk=PrimaryKey()),
                                "vals": Array(
                                    name="vals",
                                    tagged=False,
                                    dtype="integer",
                                    shape=["other-pkg.packagedata.ncon(id)"],
                                ),
                            },
                        ),
                    )
                },
            ),
        },
    )
    with pytest.raises(ValidationError, match="invalid shape element"):
        Spec(components={"gwf-bad": bad_shape_pkg})
