"""Sorting the rows of a parts list, hole, revision or other drawing table by its columns.

API facts used here (measured on NX 2406):

- ``SettingsManager.CreateTableRowSortingBuilder(table)`` takes the ``Table`` object: parts
  lists and hole tables are tables themselves, a table section has its tabular note.
- ``SortData`` names a column by its position from the left, from 0. ``Alphanumeric``
  compares numbers by value (2 before 10, -5 before -3; only a leading "-" is a sign),
  ``Alphabetic`` as text (10 before 2). A sign character sorts before the digits.
- ``SortingDirection`` reads the other way round: ``Ascending`` puts the largest text in the
  first row, ``Descending`` the smallest, in a table that grows down and in a parts list that
  grows up alike (its first row, item 1, is the lowest). A build that sorts as the names say
  is told by the rows read back, and the table is sorted once more.
- Before the first sort ``GetSortingData`` returns ``[None]``.
- NX documents no license for these calls.

A parts list renumbers its item column when its rows move, so the check compares the texts
of the sorted columns only: the same texts, in order.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, DrawingTableRef, Items, Range, forbid_extra
from nx_mcp.domains.drawing.common import shown_table, table_kind, table_tag, update
from nx_mcp.domains.drawing.tables import cells
from nx_mcp.kit import builders, drawing, readback, result, select

METHODS = {"alphanumeric": "Alphanumeric", "alphabetic": "Alphabetic"}
SORTABLE = ("parts_list", "hole", "revision", "table")


class _SortColumn(TypedDict):
    column: Annotated[int, Range(ge=0, le=100), Doc("Column index from the left, from 0")]


class SortColumn(_SortColumn, total=False):
    descending: bool


forbid_extra(SortColumn)


class TableSortingData(TypedDict):
    table: result.Row
    kind: str
    rows: Annotated[list[list[str]], Doc("The rows in their new order")]
    method: str
    by: list[dict]
    in_order: Annotated[bool, Doc("The read-back rows follow the asked order")]


def sort_key(text, method):
    """What one cell sorts by: its text in any case; alphanumeric reads the numbers in it by
    value (``A2`` before ``A10``, ``-5`` before ``-3``)."""
    text = str(text).strip().casefold()
    if method == "alphabetic":
        return (text,)
    parts = re.split(r"((?:^-)?\d+(?:\.\d+)?)", text)
    return tuple(
        (1, float(p), "") if i % 2 else (0 if p[0] < "0" else 2, 0.0, p)
        for i, p in enumerate(parts)
        if p
    )


def in_order(rows, by, method) -> bool:
    """Whether ``rows`` follow the sort columns, first column first."""

    def compare(a, b):
        for spec in by:
            left, right = (sort_key(r[spec["column"]], method) for r in (a, b))
            if left != right:
                return (left < right) != bool(spec.get("descending"))
        return True

    return all(compare(a, b) for a, b in zip(rows, rows[1:], strict=False))


def _native_table(tx, obj):
    """``(NXOpen table, tag of its cells)`` of a drawing table."""
    tag = table_tag(tx, obj)
    if type(obj).__name__ == "TableSection":
        return tx.nx.TaggedObjectManager.GetTaggedObject(tag), tag
    return obj, tag


def _column_texts(rows, by):
    return [Counter(r[spec["column"]] for r in rows) for spec in by]


def _turned(by):
    return [{**spec, "descending": not spec.get("descending", False)} for spec in by]


def _sort_data(tx, by, reversed_names):
    """The NX sort columns; ``reversed_names``: NX's ``Ascending`` puts the largest first."""
    S = tx.nx.Annotations.TableCommonSortingBuilder
    out = []
    for spec in by:
        item = S.SortData()
        item.ColumnPosition = int(spec["column"])
        down = bool(spec.get("descending")) != reversed_names
        item.SortingDirection = (
            S.SortingDirection.Descending if down else S.SortingDirection.Ascending
        )
        out.append(item)
    return out


@tool(
    effect="model",
    label="Sort drawing table",
    summary="Sort table {table}",
    keywords=(
        "sort parts list",
        "sort table rows",
        "order bom",
        "parts list order",
        "sort hole table",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    invalidates="deleted",
    example={"table": "t:5", "by": [{"column": 1}]},
)
def nx_set_table_sorting(
    tx: Tx,
    *,
    table: DrawingTableRef,
    by: Annotated[list[SortColumn], Items(1, 5), Doc("Sort columns, the main one first")],
    method: Annotated[
        Literal["alphanumeric", "alphabetic"],
        Doc("alphanumeric: numbers by value (2 before 10); alphabetic: as text"),
    ] = "alphanumeric",
) -> TableSortingData:
    """Sort the rows of a parts list, hole, revision or general drawing table by its columns.
    nx_get_drawing_table shows the columns. A parts list renumbers its item column. The new
    order is read back; in_order is false when NX kept rows elsewhere (locked or grouped
    rows)."""
    columns = [spec["column"] for spec in by]
    if len(set(columns)) != len(columns):
        fail("NX_INVALID_ARGUMENT", "Each column can be sorted by once", field="/by")
    with tx.checks():
        obj = shown_table(
            tx, select.resolve(tx, table, "drawing_table", field="/table", work_part=True)
        )
        kind = table_kind(tx, obj)
        if kind not in SORTABLE:
            fail("NX_UNSUPPORTED_OPTION", f"A {kind or 'non-table'} is not sorted by its rows",
                 field="/table", hint="Sort a parts list, hole or revision table")  # fmt: skip
        native, tag = _native_table(tx, obj)
        before = cells(tx, tag)
        if len(before) < 2:
            fail("NX_INVALID_ARGUMENT", f"The table has {len(before)} row(s): nothing to sort",
                 field="/table")  # fmt: skip
        width = len(before[0])
        for i, column in enumerate(columns):
            if column >= width:
                fail("NX_INVALID_ARGUMENT", f"The table has {width} columns (0 to {width - 1})",
                     field=f"/by/{i}/column")  # fmt: skip
        sheet = drawing.sheet_of_annotation(tx, obj)
        if sheet is None:
            fail("NX_UNSUPPORTED_OPTION", "The table lies on no drawing sheet", field="/table")
    factory = tx.part.SettingsManager.CreateTableRowSortingBuilder
    with drawing.on_sheet(tx, sheet):
        for reversed_names in (True, False):
            with builders.build(tx, factory, native) as b:
                sorting = b.TableCommonSorting
                methods = tx.nx.Annotations.TableCommonSortingBuilder.MethodType
                sorting.Method = getattr(methods, METHODS[method])
                sorting.SetSortingData(_sort_data(tx, by, reversed_names))
                b.commit(validate=True)
            update(tx)
            after = cells(tx, tag)
            backwards = in_order(after, _turned(by), method) and not in_order(after, by, method)
            if len(after) != len(before) or not backwards:
                break
    readback.expect(len(after) == len(before), "rows", "NX changed the number of rows",
                    before=len(before), after=len(after))  # fmt: skip
    readback.expect(
        _column_texts(after, by) == _column_texts(before, by),
        "rows",
        "The sorted columns hold other texts than before",
    )
    ordered = in_order(after, by, method)
    if not ordered:
        tx.warn("NX_UPDATE_WARNING", "The rows do not follow the asked order: NX kept locked or "
                "grouped rows in place, or sorts these texts another way (see rows)")  # fmt: skip
    if after == before:
        tx.warn("NX_NO_EFFECT", "The rows kept their order")
    tx.modified(obj, "drawing_table")
    return {
        "table": tx.ref(obj, "drawing_table"),
        "kind": kind,
        "rows": after,
        "method": method,
        "by": [{"column": s["column"], "descending": bool(s.get("descending"))} for s in by],
        "in_order": ordered,
    }
