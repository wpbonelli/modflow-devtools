"""Tests for ``modflow_devtools.dims``."""

from __future__ import annotations

import subprocess
import sys

import pytest

from modflow_devtools.dims import dim_input, dim_value, split_bound


def test_import_has_no_spec_or_pydantic_dependency() -> None:
    code = (
        "import sys, warnings\n"
        "with warnings.catch_warnings(record=True) as caught:\n"
        "    warnings.simplefilter('always')\n"
        "    from modflow_devtools.dims import dim_input, dim_value, split_bound\n"
        "assert caught == [], caught\n"
        "assert 'modflow_devtools.spec' not in sys.modules\n"
        "assert 'pydantic' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_split_bound_and_dim_helpers() -> None:
    assert split_bound("<=maxbound") == ("<=", "maxbound")
    assert split_bound("nodes") == (None, "nodes")
    assert dim_value("nrow * ncol", lookup={"nrow": 3, "ncol": 4}.get) == 12
    assert dim_input("nlay + 1", length=5) == ("nlay", 4)
    with pytest.raises(ValueError, match="split_bound"):
        dim_value("<=maxbound", lookup={"maxbound": 3}.get)
