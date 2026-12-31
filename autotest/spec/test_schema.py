"""Tests for the unified MODFLOW 6 specification schema and validation."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Literal

import pytest
import tomli
import tomli_w
from pydantic import ValidationError

from modflow_devtools.dfns.schema import Dfns
from modflow_devtools.spec import (
    Array,
    Block,
    CellID,
    File,
    ForeignKey,
    InputDim,
    Integer,
    Keyword,
    List,
    Model,
    Package,
    PrimaryKey,
    Record,
    RoleImplementation,
    Simulation,
    Spec,
    String,
    Union,
    Variant,
    check_strict,
    component_json_schema,
    convert_dfns,
    iter_subfields,
    validate,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_V2_SNAPSHOTS = _REPO_ROOT / "autotest" / "dfns" / "__snapshots__" / "v2.0.0.dev3"
_SCHEMA_JSON = _REPO_ROOT / "modflow_devtools" / "spec" / "schema.json"


@pytest.fixture(scope="module")
def legacy_dfns() -> Dfns:
    return Dfns.load(_V2_SNAPSHOTS)


@pytest.fixture(scope="module")
def full_spec(legacy_dfns: Dfns) -> Spec:
    return convert_dfns(legacy_dfns)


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
            expected = legacy_comp.render(developmode=devmode)
            if name == "prt-prp":
                expected = expected.replace(
                    "  <releasesetting>\n  <releasesetting>\n  ...",
                    "  [ALL]\n  [FIRST]\n  [LAST]\n  [FREQUENCY <frequency>]\n"
                    "  [STEPS <steps(<=nstp)>]\n  [FRACTION <fraction(<=nstp)>]",
                )
            assert new_comp.render(developmode=devmode) == expected


def test_toml_roundtrip_full_corpus(full_spec: Spec, tmp_path: Path) -> None:
    written = full_spec.dump_dir(tmp_path)
    assert len(written) == len(full_spec.components)
    reloaded = Spec.load(tmp_path)
    assert reloaded == full_spec


def test_block_fields_and_list_columns_are_not_nested(full_spec: Spec) -> None:
    period = full_spec.components["gwf-chd"].dump(exclude_defaults=True)["blocks"]["period"]
    assert list(period) == ["header", "persistence", "stress_period_data"]
    rows = period["stress_period_data"]
    assert "item" not in rows
    assert list(rows["fields"]) == ["cellid", "head", "aux", "boundname"]

    period = full_spec.components["gwf-oc"].dump(exclude_defaults=True)["blocks"]["period"]
    assert list(period["stress_period_data"]["arms"]) == ["saverecord", "printrecord"]


@pytest.mark.parametrize("name", ["name", "fields", "header", "write_if_empty"])
def test_block_rejects_reserved_field_names(name: str) -> None:
    with pytest.raises(ValidationError, match="reserved"):
        Block(name="options", fields={name: Keyword(name=name)})


def test_list_requires_fields_or_arms() -> None:
    columns = {"id": Integer(name="id", tagged=False)}
    with pytest.raises(ValidationError, match="exactly one of 'fields' or 'arms'"):
        List(name="rows")
    with pytest.raises(ValidationError, match="exactly one of 'fields' or 'arms'"):
        List(name="rows", fields=columns, arms=columns)


def test_load_rejects_unknown_block_attribute(tmp_path: Path) -> None:
    (tmp_path / "gwf-x.toml").write_text(
        'name = "gwf-x"\ntype = "package"\n[blocks.dimensions]\nwrite_if_emtpy = true\n'
    )
    with pytest.raises(ValueError, match="write_if_emtpy"):
        Spec.load(tmp_path)


def test_columns_are_untagged_by_default(tmp_path: Path) -> None:
    (tmp_path / "gwf-x.toml").write_text(
        """
        name = "gwf-x"
        type = "package"
        [blocks.data.width]
        type = "integer"
        [blocks.data.rows]
        type = "list"
        [blocks.data.rows.fields]
        id = { type = "integer" }
        width = { type = "integer", tagged = true }
        [blocks.data.rows.fields.setting]
        type = "union"
        arms = { rate = { type = "double" } }
        [observations.flow]
        type = "union"
        [observations.flow.arms]
        boundname = { type = "string" }
        [observations.flow.arms.connection]
        type = "record"
        [observations.flow.arms.connection.fields.id]
        type = "union"
        arms = { ifno = { type = "integer" }, boundname = { type = "string" } }
        """
    )
    comp = Spec.load(tmp_path).components["gwf-x"]
    assert comp.blocks is not None and comp.observations is not None
    fields = comp.blocks["data"].fields
    assert fields["width"].tagged
    columns = fields["rows"].children
    assert not columns["id"].tagged
    assert columns["width"].tagged
    assert columns["setting"].children["rate"].tagged
    assert not any(f.tagged for f in iter_subfields(comp.observations["flow"]))

    dumped = comp.dump(exclude_defaults=True)
    rows = dumped["blocks"]["data"]["rows"]["fields"]
    assert "tagged" not in rows["id"]
    assert rows["width"]["tagged"] is True
    assert "tagged" not in str(dumped["observations"])


def test_simple_dims_are_strings(full_spec: Spec) -> None:
    chd = full_spec.components["gwf-chd"].dump(exclude_defaults=True)
    assert chd["dims"]["maxbound"] == "maxbound"
    assert chd["runtime_dims"]["nbound"] == "rp"
    dis = full_spec.components["gwf-dis"].dump(exclude_defaults=True)
    assert dis["dims"]["nlay"] == {"value": "nlay", "scope": "model"}


def test_toml_arrays_fit_on_one_line_when_short(full_spec: Spec) -> None:
    toml = full_spec.components["gwf-chd"].dump_toml()
    assert 'shape = ["ncolbnd", "nbound"]\n' in toml
    for comp in full_spec.components.values():
        text = comp.dump_toml()
        assert tomli.loads(text) == tomli.loads(tomli_w.dumps(tomli.loads(text)))
        assert all(len(line) <= 100 for line in text.split("\n") if line.endswith('"]'))


def test_header_is_a_field(full_spec: Spec) -> None:
    def period(cname: str) -> dict:
        return full_spec.components[cname].dump(exclude_defaults=True)["blocks"]["period"]

    chd = period("gwf-chd")
    assert list(chd) == ["header", "persistence", "stress_period_data"]
    assert chd["header"]["name"] == "iper"
    assert "tagged" not in chd["header"]
    assert period("gwf-chdg")["clear_if_empty"] is True
    assert "clear_if_empty" not in period("gwf-rcha")


def test_schema_json_up_to_date() -> None:
    assert _SCHEMA_JSON.is_file()
    assert json.loads(_SCHEMA_JSON.read_text(encoding="utf-8")) == component_json_schema()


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
    assert full_spec.classify_option("gwf-rcha", "readasarrays") == "layout"
    assert full_spec.classify_option("gwf-npf", "k22overk") == "layout"
    assert full_spec.classify_option("gwf-rcha", "fixed_cell") == "logical"
    assert "layer_array_bound" in full_spec.roles_for("gwf-rcha")
    assert "bound" in full_spec.roles_for("gwf-rch")
    assert "bound" not in full_spec.roles_for("gwf-rcha")
    assert set(full_spec.implementations_of("mover_receiver")) == {
        "gwf-lak",
        "gwf-maw",
        "gwf-sfr",
        "gwf-uzf",
    }
    assert all(
        impl.when == "mover"
        for role in ("mover_provider", "mover_receiver")
        for impl in full_spec.implementations_of(role).values()
    )
    assert full_spec.classify_option("gwf-rcha", "save_flows") == "directive"

    assert full_spec.base_component("utl-spc") is None
    assert full_spec.base_component("utl-spca") == "utl-spc"

    # Mixed option stays isolated to CSUB HEAD_BASED.
    mixed = {
        cname: [
            oname
            for oname in opt_block.fields
            if full_spec.classify_option(cname, oname) == "mixed"
        ]
        for cname, comp in full_spec.components.items()
        if (opt_block := (comp.blocks or {}).get("options")) is not None
    }
    assert {k: v for k, v in mixed.items() if v} == {"gwf-csub": ["head_based"]}


def test_file_columns(full_spec: Spec) -> None:
    found: dict[tuple[str, str, str], dict[str, str]] = {}

    def walk(cname: str, bname: str, fields: dict) -> None:
        for field in fields.values():
            if isinstance(field, File) and field.columns is not None:
                found[(cname, bname, field.name)] = field.columns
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
        ("sim-nam", "models", "mfname"): {"ftype": "mtype"},
        ("sim-nam", "exchanges", "exgfile"): {
            "ftype": "exgtype",
            "model1": "exgmnamea",
            "model2": "exgmnameb",
        },
        ("sim-nam", "solutiongroup", "slnfname"): {"ftype": "slntype"},
        ("chf-nam", "packages", "fname"): {"ftype": "ftype"},
        ("gwe-nam", "packages", "fname"): {"ftype": "ftype"},
        ("gwf-nam", "packages", "fname"): {"ftype": "ftype"},
        ("gwt-nam", "packages", "fname"): {"ftype": "ftype"},
        ("olf-nam", "packages", "fname"): {"ftype": "ftype"},
        ("prt-nam", "packages", "fname"): {"ftype": "ftype"},
    }
    assert found == expected


def _link_spec(file: File) -> dict:
    fields = {
        "ftype": String(name="ftype", tagged=False),
        "num": Integer(name="num", tagged=False),
        file.name: file,
    }
    block = Block(name="packages", fields={"packages": List(name="packages", fields=fields)})
    return {
        "sim-nam": Simulation(name="sim-nam"),
        "gwf-nam": Model(
            name="gwf-nam", parent="sim-nam", ftype="GWF6", blocks={"packages": block}
        ),
        "gwf-ic": Package(name="gwf-ic", parent="gwf-nam", ftype="IC6"),
        "gwf-npf": Package(name="gwf-npf", parent="gwf-nam", ftype="NPF6"),
    }


@pytest.mark.parametrize(
    "columns, match",
    [
        (None, "columns has no 'ftype'"),
        ({"model1": "ftype"}, "columns has no 'ftype'"),
        ({"ftype": "num"}, "not a sibling String"),
        ({"ftype": "missing_col"}, "not a sibling String"),
    ],
)
def test_file_ftype_column_required(columns, match) -> None:
    """A file that can hold several file types needs a string column for its type."""
    file = File(name="fname", direction="in", component="package", columns=columns)
    with pytest.raises(ValidationError, match=match):
        Spec(components=_link_spec(file))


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


def test_period_persistence_and_clear_if_empty(full_spec: Spec) -> None:
    def block_of(cname: str, bname: str) -> Block:
        comp = full_spec.components[cname]
        assert comp.blocks is not None
        return comp.blocks[bname]

    for cname, bname in [
        ("sim-nam", "solutiongroup"),
        ("utl-obs", "continuous"),
        ("utl-tas", "time"),
    ]:
        b = block_of(cname, bname)
        assert (b.persistence, b.clear_if_empty) == ("none", False)

    for cname in ["gwf-chd", "gwf-wel", "gwf-mvr", "gwf-oc", "prt-prp"]:
        b = block_of(cname, "period")
        assert (b.persistence, b.clear_if_empty) == ("replace", True)

    for cname in ["gwf-rcha", "gwf-evta", "utl-spca"]:
        b = block_of(cname, "period")
        assert (b.persistence, b.clear_if_empty) == ("per_array", False)

    for cname in ["gwf-chdg", "gwf-drng", "gwf-ghbg", "gwf-rivg", "gwf-welg"]:
        b = block_of(cname, "period")
        assert (b.persistence, b.clear_if_empty) == ("per_array", True)

    for cname in ["gwf-sfr", "gwf-lak", "gwf-maw", "gwf-uzf", "gwf-sto", "utl-spc", "utl-tvk"]:
        b = block_of(cname, "period")
        assert (b.persistence, b.clear_if_empty) == ("per_setting", False)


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
    # A top-level field of the options block requires a label.
    with pytest.raises(ValidationError, match="requires a label"):
        Package(
            name="gwf-bad",
            blocks={"options": Block(name="options", fields={"newton": Keyword(name="newton")})},
        )

    # A label outside the options block is rejected.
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

    # A label on a nested subfield inside the options block is rejected.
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


def test_option_classification_is_read_from_the_field() -> None:
    pkg = Package(
        name="gwf-npf",
        blocks={
            "options": Block(
                name="options",
                fields={
                    "save_flows": Keyword(name="save_flows", label="directive"),
                    "k22overk": Keyword(name="k22overk", label="layout"),
                },
            )
        },
    )
    spec = Spec(components={"gwf-npf": pkg})
    assert spec.classify_option("gwf-npf", "save_flows") == "directive"
    assert spec.classify_option("gwf-npf", "k22overk") == "layout"
    assert spec.option("gwf-npf", "newton") is None
    assert spec.option("gwf-sto", "save_flows") is None
    with pytest.raises(KeyError, match="newton"):
        spec.classify_option("gwf-npf", "newton")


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

    with pytest.raises(ValidationError):
        Package(name="gwf-bad", roles={"not_a_role": RoleImplementation(bound="maxbound")})

    # Bad variant: self-reference and non-layout option.
    bad_self = Package(
        name="gwf-rcha",
        variant=Variant(base="gwf-rcha", option="save_flows"),
        blocks={
            "options": Block(
                name="options",
                fields={"save_flows": Keyword(name="save_flows", label="directive")},
            )
        },
    )
    issues = validate(Spec(components={"gwf-rcha": bad_self}))
    assert {i.check for i in issues} == {"variant_base", "variant_option"}

    # Bad role gate and missing bound dim.
    exg = Package(
        name="exg-foo",
        parent="sim-nam",
        subtype="exchange",
        roles={"mover_provider": RoleImplementation(bound="missing_dim", when="mover")},
    )
    issues = validate(Spec(components={"exg-foo": exg}))
    assert {i.check for i in issues} == {"role_gate", "role_bound"}


@pytest.mark.parametrize(
    "direction,rendered",
    [("in", "FILEIN <fname>"), ("out", "FILEOUT <fname>"), (None, "<fname>")],
)
def test_file_direction_is_its_keyword(
    direction: Literal["in", "out"] | None, rendered: str
) -> None:
    file = File(name="fname", tagged=False, direction=direction, component="package")
    record = Record(
        name="record", label="directive", fields={"foo6": Keyword(name="foo6"), "fname": file}
    )
    options = Block(name="options", fields={"record": record})
    package = Package(name="gwf-foo", blocks={"options": options})
    assert f"FOO6 {rendered}" in package.render()


def test_file_without_direction_requires_component() -> None:
    with pytest.raises(ValidationError, match="requires a direction or a component"):
        File(name="fname")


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
        Block.model_validate({"name": "period", "fields": {}, "fill_forward": True})


def test_rejects_invalid_columns_cellid_model_persistence_and_shapes() -> None:
    with pytest.raises(ValidationError, match="input file with a component"):
        File(name="out", direction="out", columns={"ftype": "ftype"})
    with pytest.raises(ValidationError, match="columns cannot reference"):
        File(name="fname", direction="in", component="package", columns={"ftype": "fname"})
    with pytest.raises(ValidationError, match="'ftype', 'model1' or 'model2'"):
        File(name="fname", direction="in", component="package", columns={"name": "pname"})

    sim = Simulation(
        name="sim-nam",
        blocks={
            "models": Block(
                name="models",
                fields={
                    "models": List(
                        name="models",
                        fields={
                            "mtype": String(name="mtype", tagged=False),
                            "mfname": File(
                                name="mfname",
                                tagged=False,
                                component="model",
                                columns={"ftype": "mtype", "model1": "missing_col"},
                            ),
                        },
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
                        fields={"cellid": CellID(name="cellid", tagged=False, model="model1")},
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
                        fields={"cellidm1": CellID(name="cellidm1", tagged=False)},
                    )
                },
            )
        },
    )
    with pytest.raises(ValidationError, match="exchange's cellid must specify"):
        Spec(components={"exg-gwfgwf": bad_exg})

    iper = Integer(name="iper", index=True)
    flag = {"flag": Keyword(name="flag")}
    with pytest.raises(ValidationError, match="requires an integer header"):
        Block(name="period", fields=flag, persistence="replace")
    for persistence, clear_if_empty in [("none", True), ("per_setting", True), ("replace", False)]:
        with pytest.raises(ValidationError, match="clear_if_empty can only be set"):
            Block(
                name="period",
                fields=flag,
                header=iper,
                persistence=persistence,  # type: ignore[arg-type]
                clear_if_empty=clear_if_empty,
            )
    with pytest.raises(ValidationError, match="persistence='per_array' requires at least one"):
        Block(
            name="period",
            fields={"flag": Keyword(name="flag")},
            header=iper,
            persistence="per_array",
        )
    with pytest.raises(ValidationError, match="persistence='per_setting' requires"):
        Block(
            name="period",
            fields={
                "rows": List(
                    name="rows",
                    fields={"val": String(name="val", tagged=False)},
                )
            },
            header=iper,
            persistence="per_setting",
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
                        fields={
                            "id": Integer(name="id", tagged=False, pk=PrimaryKey()),
                            "vals": Array(
                                name="vals",
                                tagged=False,
                                dtype="integer",
                                shape=["other-pkg.packagedata.ncon(id)"],
                            ),
                        },
                    )
                },
            ),
        },
    )
    with pytest.raises(ValidationError, match="invalid shape element"):
        Spec(components={"gwf-bad": bad_shape_pkg})
