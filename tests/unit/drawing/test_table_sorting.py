"""nx_set_table_sorting on the table fake: the rows move, header and texts stay."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.drawing import table_sorting
from nx_mcp.domains.drawing.common import TABLE_KIND
from tests.kit import run
from tests.unit.drawing.test_table_usability import grid_nx

TOOL = "nx_set_table_sorting"
ROWS = [["A10", "Bolt", "4"], ["A2", "Plate", "1"], ["A1", "Bolt", "12"]]


def sort_nx(kind="revision", rows=ROWS):
    """A sheet with one table made by ``nx_create_drawing_table``; NX's sort is played on
    the fake's rows by the sort data the builder was given: ``Ascending`` puts the largest
    text first, as NX 2406 does (``nx.as_named``: a build that sorts as the names say)."""
    nx = grid_nx()
    made = run(nx, "nx_create_drawing_table", kind=kind, sheet=nx.sheet_obj.ref,
               position=[250, 200], rows=rows, widths=[40] * len(rows[0]))  # fmt: skip
    assert made.ok, made
    nx.table = made.data["table"]["id"]
    (nx.note, grid), nx.locked = next(iter(nx.grid.notes.items())), False
    nx.as_named = False
    nx.nx.TaggedObjectManager = NS(GetTaggedObject=lambda tag: ("TABLE", tag))
    S = nx.nx.Annotations.TableCommonSortingBuilder
    S.SortData = lambda: NS(ColumnPosition=None, SortingDirection=None)

    def commit(b):
        nx.given = b.args[0]
        sorting = b.TableCommonSorting
        method = "alphabetic" if sorting.Method is S.MethodType.Alphabetic else "alphanumeric"
        nx.data = sorting.SetSortingData.calls[-1][0][0]
        for item in [] if nx.locked else reversed(nx.data):
            col = grid["cols"][item.ColumnPosition]
            grid["rows"].sort(
                key=lambda row, col=col: table_sorting.sort_key(nx.grid.text[(row, col)], method),
                reverse=(item.SortingDirection is S.SortingDirection.Descending) is nx.as_named,
            )

    nx.part.SettingsManager = NS(
        CreateTableRowSortingBuilder=lambda table: nx.builder("TableRowSortingBuilder", table)
    )
    nx.on_commit("TableRowSortingBuilder", commit)
    return nx


def first(ok):
    return [row[0] for row in ok.data["rows"]]


def test_numbers_sort_by_value_or_as_text():
    nx = sort_nx()
    ok = run(nx, TOOL, table=nx.table, by=[{"column": 0}])
    assert ok.ok, ok
    assert first(ok) == ["A1", "A2", "A10"] and ok.data["in_order"] and not ok.warnings
    assert nx.given == ("TABLE", nx.note)  # the cells table behind the section
    ok = run(nx, TOOL, table=nx.table, by=[{"column": 0}], method="alphabetic")
    assert first(ok) == ["A1", "A10", "A2"] and nx.live_builders == 0


def test_a_second_column_settles_ties_and_each_has_its_direction():
    nx = sort_nx()
    ok = run(nx, TOOL, table=nx.table, by=[{"column": 1}, {"column": 2, "descending": True}])
    assert ok.data["rows"] == [ROWS[2], ROWS[0], ROWS[1]]  # Bolt 12, Bolt 4, Plate 1
    assert ok.data["by"] == [
        {"column": 1, "descending": False}, {"column": 2, "descending": True}
    ]  # fmt: skip
    assert [d.ColumnPosition for d in nx.data] == [1, 2]
    again = run(nx, TOOL, table=nx.table, by=[{"column": 1}, {"column": 2, "descending": True}])
    assert [w["code"] for w in again.warnings] == ["NX_NO_EFFECT"]


def test_a_build_that_sorts_as_its_names_say_is_sorted_once_more():
    nx = sort_nx()
    nx.as_named = True
    ok = run(nx, TOOL, table=nx.table, by=[{"column": 0}])
    assert first(ok) == ["A1", "A2", "A10"] and ok.data["in_order"] and not ok.warnings
    down = run(nx, TOOL, table=nx.table, by=[{"column": 0, "descending": True}])
    assert first(down) == ["A10", "A2", "A1"] and nx.live_builders == 0


def test_refusals_come_before_nx():
    nx = sort_nx()
    count = len(nx.builders)
    for by, field in (
        ([{"column": 3}], "/by/0/column"),
        ([{"column": 0}, {"column": 7}], "/by/1/column"),
        ([{"column": 0}, {"column": 0, "descending": True}], "/by"),
    ):
        bad = run(nx, TOOL, table=nx.table, by=by)
        assert bad.error["field"] == field and bad.mutation_outcome == "not_started"
    assert len(nx.builders) == count
    one = sort_nx(rows=ROWS[:1])
    assert run(one, TOOL, table=one.table, by=[{"column": 0}]).error["field"] == "/table"
    title = sort_nx()
    title.part.Annotations.TableSections[0].SetAttribute(TABLE_KIND, "title_block")
    bad = run(title, TOOL, table=title.table, by=[{"column": 0}])
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION" and bad.mutation_outcome == "not_started"


def test_rows_nx_keeps_are_told_and_lost_rows_roll_back():
    nx = sort_nx()
    nx.locked = True
    kept = run(nx, TOOL, table=nx.table, by=[{"column": 0}])
    assert kept.ok and kept.data["in_order"] is False
    assert [w["code"] for w in kept.warnings] == ["NX_UPDATE_WARNING", "NX_NO_EFFECT"]
    nx.on_commit("TableRowSortingBuilder", lambda b: nx.grid.notes[nx.note]["rows"].pop())
    bad = run(nx, TOOL, table=nx.table, by=[{"column": 0}])
    assert bad.error["details"]["check"] == "rows" and bad.mutation_outcome == "rolled_back"
    nx.refuse("TableRowSortingBuilder")
    bad = run(nx, TOOL, table=nx.table, by=[{"column": 0}])
    assert bad.error["code"] == "NX_BUILD_FAILED" and nx.live_builders == 0


@pytest.mark.parametrize(
    ("low", "high", "method"),
    [("2", "10", "alphanumeric"), ("10", "2", "alphabetic"), ("bolt", "NUT", "alphabetic"),
     ("M6x20", "M12x5", "alphanumeric"), ("", "a", "alphanumeric"),
     ("-5", "-3", "alphanumeric"), ("-3", "1.5", "alphanumeric"), ("a-1", "a-2", "alphanumeric"),
     ("-", "-5", "alphanumeric"), ("-3", "-5", "alphabetic"), ("10", "a-1", "alphanumeric")],
)  # fmt: skip
def test_the_order_of_two_texts(low, high, method):
    by = [{"column": 0}]
    assert table_sorting.in_order([[low], [high]], by, method)
    assert not table_sorting.in_order([[high], [low]], by, method)
    assert table_sorting.in_order([[high], [low]], [{"column": 0, "descending": True}], method)
