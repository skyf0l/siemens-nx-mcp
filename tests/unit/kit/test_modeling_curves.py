"""kit.modeling_curves on the shared fake: rows, samples and the arc-length table."""

import math

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.kit import curve as kcurve
from nx_mcp.kit import modeling_curves as mc
from tests.unit.freeform.fakes import Polyline
from tests.unit.modeling.fakes import feature
from tests.unit.modeling.shape_fakes import Arc, curve, curve_feature, shaped_nx


def test_row_and_samples_of_an_inch_part():
    nx = shaped_nx("in")
    c = curve(nx, Polyline([(0, 0, 0), (3, 4, 0)]))
    row = mc.row(nx.tx, c)
    assert abs(row["length"] - 5) < 1e-9 and row["start"] == [0.0, 0.0, 0.0]
    assert row["end"] == [3.0, 4.0, 0.0] and row["closed"] is False
    assert mc.samples(nx.tx, c, 3)[1] == [1.5, 2.0, 0.0]
    assert mc.row(nx.tx, curve(nx, Arc((0, 0, 0), 2)))["closed"] is True
    assert mc.limit(nx.tx, [0, 0, 0]) == pytest.approx(0.01 / 25.4 + 1e-6)


def test_arc_table_follows_length_not_parameter():
    nx = shaped_nx()
    c = curve(nx, Polyline([(0, 0, 0), (10, 0, 0), (40, 0, 0)]))  # 1 : 3 in one parameter
    with kcurve.evaluator(nx.tx, c) as e:
        table = mc.ArcTable(e)
    assert table.share(0.5) == pytest.approx(0.25) and table.share(1.0) == pytest.approx(1.0)
    assert table.parameter(0.25) == pytest.approx(0.5) and table.parameter(1.0) == 1.0
    assert mc.at_percent(nx.tx, c, 50) == pytest.approx([20, 0, 0])
    ring = curve(nx, Arc((0, 0, 0), 10))
    assert mc.at_percent(nx.tx, ring, 25) == pytest.approx([0, 10, 0], abs=1e-6)


def test_made_needs_a_curve():
    nx = shaped_nx()
    f = curve_feature(nx, "LINE", Polyline([(0, 0, 0), (1, 0, 0)]))
    assert len(mc.made(f)) == 1
    empty = feature(nx, "LINE")
    empty.GetEntities = lambda: []
    with pytest.raises(NXError) as error:
        mc.made(empty)
    assert error.value.details["check"] == "curves"
    assert mc.clean([1e-12, math.pi, -1e-10]) == [0.0, math.pi, 0.0]
