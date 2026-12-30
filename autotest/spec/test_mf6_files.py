"""Tests for the input-file encoding IDL (``formats/mf6_files/``) and validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from modflow_devtools.dfns.schema import Dfns
from modflow_devtools.spec.formats.mf6_files import (
    Array,
    Block,
    BlockHeader,
    CellID,
    File,
    ForeignKey,
    InputDim,
    Integer,
    Keyword,
    List,
    Mf6FileSpecs,
    Model,
    Package,
    PrimaryKey,
    Record,
    Simulation,
    String,
    Union,
    component_json_schema,
    convert_dfns,
)
from modflow_devtools.spec.logical import check_logical_strict, load_logical, validate_logical

_REPO_ROOT = Path(__file__).resolve().parents[2]
_V2_SNAPSHOTS = _REPO_ROOT / "autotest" / "dfns" / "__snapshots__" / "v2.0.0.dev3"
_SCHEMA_JSON = _REPO_ROOT / "modflow_devtools" / "spec" / "formats" / "mf6_files" / "schema.json"


@pytest.fixture(scope="module")
def legacy_dfns() -> Dfns:
    return Dfns.load(_V2_SNAPSHOTS)


@pytest.fixture(scope="module")
def file_specs(legacy_dfns: Dfns) -> Mf6FileSpecs:
    return convert_dfns(legacy_dfns)


def test_convert_full_corpus_and_validate_with_logical(
    legacy_dfns: Dfns, file_specs: Mf6FileSpecs
) -> None:
    logical = load_logical()
    assert len(file_specs.components) == len(legacy_dfns.components) == 129
    assert validate_logical(logical, file_specs) == []
    check_logical_strict(logical, file_specs)


def test_render_invariance_across_full_corpus(legacy_dfns: Dfns, file_specs: Mf6FileSpecs) -> None:
    for name, legacy_comp in sorted(legacy_dfns.components.items()):
        new_comp = file_specs.components[name]
        for devmode in (False, True):
            assert new_comp.render(developmode=devmode) == legacy_comp.render(developmode=devmode)


def test_toml_roundtrip_full_corpus(file_specs: Mf6FileSpecs, tmp_path: Path) -> None:
    written = file_specs.dump_dir(tmp_path)
    assert len(written) == len(file_specs.components)
    reloaded = Mf6FileSpecs.load(tmp_path)
    assert reloaded == file_specs


def test_schema_json_up_to_date() -> None:
    assert _SCHEMA_JSON.is_file()
    on_disk = json.loads(_SCHEMA_JSON.read_text(encoding="utf-8"))
    assert on_disk == component_json_schema()


def test_spec_import_emits_only_its_own_warning() -> None:
    import subprocess
    import sys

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


def test_all_seven_hosted_binding_families(file_specs: Mf6FileSpecs) -> None:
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

    for cname, comp in file_specs.components.items():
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


def test_two_model_cellids_use_model1_and_model2(file_specs: Mf6FileSpecs) -> None:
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

    for cname, comp in file_specs.components.items():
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


def test_period_persistence_and_empty_clears(file_specs: Mf6FileSpecs) -> None:
    def header_of(cname: str, bname: str) -> BlockHeader:
        comp = file_specs.components[cname]
        assert comp.blocks is not None
        header = comp.blocks[bname].header
        assert header is not None
        return header

    # Repeating non-period blocks: no fill-forward
    for cname, bname in [
        ("sim-nam", "solutiongroup"),
        ("utl-obs", "continuous"),
        ("utl-tas", "time"),
    ]:
        h = header_of(cname, bname)
        assert (h.persistence, h.empty_clears) == ("none", False)

    # List stress packages, MVR, OC, PRP: full replacement, empty clears
    for cname in ["gwf-chd", "gwf-wel", "gwf-mvr", "gwf-oc", "prt-prp"]:
        h = header_of(cname, "period")
        assert (h.persistence, h.empty_clears) == ("replace", True)

    # Layer-array packages (READASARRAYS): per-array retention, empty does not clear
    for cname in ["gwf-rcha", "gwf-evta", "utl-spca"]:
        h = header_of(cname, "period")
        assert (h.persistence, h.empty_clears) == ("per_array", False)

    # Grid-array packages (READARRAYGRID): per-array retention, empty clears
    for cname in ["gwf-chdg", "gwf-drng", "gwf-ghbg", "gwf-rivg", "gwf-welg"]:
        h = header_of(cname, "period")
        assert (h.persistence, h.empty_clears) == ("per_array", True)

    # Advanced packages, STO, SPC, TVK, TVS: per-setting updates, empty does not clear
    for cname in ["gwf-sfr", "gwf-lak", "gwf-maw", "gwf-uzf", "gwf-sto", "utl-spc", "utl-tvk"]:
        h = header_of(cname, "period")
        assert (h.persistence, h.empty_clears) == ("per_setting", False)


def test_preserves_developmode_and_local_bound_fks(file_specs: Mf6FileSpecs) -> None:
    dev_comps = sorted(n for n, c in file_specs.components.items() if c.developmode)
    assert len(dev_comps) == 29
    assert "chf-nam" in dev_comps
    assert "olf-nam" in dev_comps
    assert "exg-chfgwf" in dev_comps
    assert "exg-olfgwf" in dev_comps

    for exg in ("exg-gwfgwf", "exg-gwtgwt", "exg-gwegwe"):
        obs = file_specs.components[exg].observations
        assert obs is not None
        flow_ja = obs["flow-ja-face"]
        assert isinstance(flow_ja, Union)
        iexg = flow_ja.arms["iexg"]
        assert isinstance(iexg, Integer)
        assert iexg.fk == ForeignKey(bound="nexg")


def test_rejects_cross_component_fk_and_legacy_attrs() -> None:
    # Cross-component 3-part FK path rejected
    with pytest.raises(ValidationError, match=r"local 'block\.field'"):
        ForeignKey(path="sim-nam.models.mname")

    # Legacy ForeignKey attributes rejected (extra="forbid")
    for extra_kw in ({"key": "bound"}, {"rule": "flow_model"}, {"param": "flow_model"}):
        with pytest.raises(ValidationError):
            ForeignKey.model_validate({"path": "packages.pname", **extra_kw})

    # Bound FK cannot take a scope
    with pytest.raises(ValidationError, match="bound fk takes no scope"):
        ForeignKey(bound="nexg", scope="mname")

    # Legacy Component/Model/File/BlockHeader attributes rejected
    with pytest.raises(ValidationError):
        Package.model_validate({"name": "gwf-chd", "keys": {"bound": "<=maxbound"}})
    with pytest.raises(ValidationError):
        Package.model_validate({"name": "gwf-chd", "memory": {}})
    with pytest.raises(ValidationError):
        Package.model_validate({"name": "gwf-chd", "runtime_dims": {}})
    with pytest.raises(ValidationError):
        Package.model_validate({"name": "gwf-chd", "params": {}})
    with pytest.raises(ValidationError):
        Model.model_validate({"name": "gwf-nam", "solution": "sln-ims"})
    with pytest.raises(ValidationError):
        Model.model_validate({"name": "gwf-nam", "dependent_variable": "head"})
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
    # File.hosts requires direction="in" and component
    with pytest.raises(ValidationError, match="direction='in'"):
        File(name="out", direction="out", hosts={"name": "pname"})
    with pytest.raises(ValidationError, match="hosts cannot reference"):
        File(name="fname", direction="in", component="package", hosts={"name": "fname"})

    # File.hosts sibling must exist in enclosing record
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
        Mf6FileSpecs(components={"sim-nam": sim, "gwf-nam": model})

    # CellID.model rejects legacy "1"/"2"
    with pytest.raises(ValidationError):
        CellID.model_validate({"name": "cellid", "tagged": False, "model": "1"})

    # CellID.model="model1" rejected on single-model package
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
        Mf6FileSpecs(components={"gwf-nam": model, "gwf-chd": bad_pkg})

    # Exchange CellID without model rejected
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
        Mf6FileSpecs(components={"exg-gwfgwf": bad_exg})

    # BlockHeader persistence / empty_clears validation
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

    # Cross-component shape lookup rejected (only local block.column(fk) allowed)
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
        Mf6FileSpecs(components={"gwf-bad": bad_shape_pkg})
