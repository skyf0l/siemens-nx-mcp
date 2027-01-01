"""The WAVE links of a part: what each one copies, from which part, and whether it still
follows its source (NX: Part Navigator link state, Interpart Link Browser).

NXOpen contract used here (replayed on NX 2406):

- UF ``Wave.IsLinkBroken`` tells a broken link; ``AskBrokenLinkSourcePart`` still names
  the part it came from. ``AskLinkSource(tag, False)`` never loads a part: a source
  whose part is not loaded answers 0 or refuses, and the link is ``source_unloaded``.
- ``Feature.IsOutOfDate`` needs the solid modeling licence; where NX refuses it,
  ``out_of_date`` is null.
- Live names (recorded with nx_create_wave_link): ``LINKED_BODY``, ``LINKED_FACE``,
  ``LINKED_CURVE``, ``LINKED_SKETCH``. A linked feature is recognised by that prefix in its
  type or journal identifier (``LINKED_BODY(3)``), whatever its name is. The names an
  engineer can edit count only when NX answers as for a link (broken, or a source): an
  extrude may be called ``LINKED_PLATE``. A kind outside :data:`KINDS` is reported as
  ``other``.
"""

from __future__ import annotations

import contextlib
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Offset, PageLimit
from nx_mcp.domains.assembly import common
from nx_mcp.kit import features as kfeatures
from nx_mcp.kit import parts as kparts
from nx_mcp.kit import result

PREFIX = "LINKED"
KINDS = ("body", "face", "curve", "datum", "sketch", "point", "region", "mirror")
STATES = ("current", "out_of_date", "source_unloaded", "broken")


class LinkSource(TypedDict):
    part: str | None
    object: str | None


class LinkRow(TypedDict):
    feature: result.Row
    kind: str
    state: str
    out_of_date: bool | None
    source: LinkSource


class LinkList(TypedDict):
    items: list[LinkRow]
    counts: dict[str, int]
    page: dict


def _linked(*texts) -> list[str]:
    """The ``texts`` that start as NX names its linked features."""
    labels = [str(t or "").upper().replace(" ", "_") for t in texts]
    return [t for t in labels if t.startswith(PREFIX)]


def _names(feature) -> list[str]:
    texts = [getattr(feature, "Name", "")]
    with contextlib.suppress(Exception):
        texts.append(feature.GetFeatureName())
    return texts


def _answers(tx, feature) -> bool:
    """Whether NX treats ``feature`` as a link: a broken one, or one with a source."""
    try:
        return is_broken(tx, feature) or source_of(tx, feature) is not None
    except NXError:
        return False


def link_kind(tx, feature) -> str | None:
    """The kind of a WAVE-linked feature (``other`` for one not in :data:`KINDS`), None for
    any other feature."""
    jid = str(getattr(feature, "JournalIdentifier", "") or "")
    # "LINKED_BODY(3)" is NX's own; without the number it may be a name (a renamed sketch's).
    labels = _linked(getattr(feature, "FeatureType", ""), jid if "(" in jid else "")
    if not labels:
        labels = _linked(*_names(feature))
        if not labels or not _answers(tx, feature):
            return None
    return next((k for k in KINDS for t in labels if k.upper() in t), "other")


def is_broken(tx, feature) -> bool:
    with native(default="NX_INCOMPLETE_RESULT"):
        return bool(tx.uf.Wave.IsLinkBroken(feature.Tag))


def source_of(tx, feature):
    """The live source object of a link, or None (broken, or its part is not loaded)."""
    try:
        with native(default="NX_INCOMPLETE_RESULT"):
            tag = int(tx.uf.Wave.AskLinkSource(feature.Tag, False) or 0)
            return tx.nx.TaggedObjectManager.GetTaggedObject(tag) if tag else None
    except NXError:
        return None


def _source(tx, feature, broken) -> LinkSource:
    if broken:
        with contextlib.suppress(Exception):
            path, _handle = tx.uf.Wave.AskBrokenLinkSourcePart(feature.Tag)
            return {"part": common.relative_path(tx, str(path or "")) or None, "object": None}
        return {"part": None, "object": None}
    obj = source_of(tx, feature)
    if obj is None:
        return {"part": None, "object": None}
    owner = getattr(getattr(obj, "Prototype", None) or obj, "OwningPart", None)
    name = str(getattr(obj, "Name", "") or getattr(obj, "JournalIdentifier", "") or "")
    return {
        "part": common.relative_path(tx, kparts.file_of(owner)) or None if owner else None,
        "object": name or None,
    }


def link_row(tx, feature) -> LinkRow:
    broken = is_broken(tx, feature)
    source = _source(tx, feature, broken)
    stale: bool | None = None
    if not broken:
        with contextlib.suppress(Exception):
            stale = bool(feature.IsOutOfDate())
    if broken:
        state = "broken"
    elif source["part"] is None:
        state = "source_unloaded"
    else:
        state = "out_of_date" if stale else "current"
    return {
        "feature": tx.ref(feature, "feature"),
        "kind": link_kind(tx, feature) or "other",
        "state": state,
        "out_of_date": stale,
        "source": source,
    }


@tool(
    effect="read",
    label="List WAVE links",
    summary="WAVE links",
    keywords=(
        "list wave links",
        "broken link",
        "interpart link browser",
        "out of date link",
        "link source part",
    ),
    requires=("work_part",),
    cost="light",
    example={"state": "broken"},
)
def nx_list_wave_links(
    tx: Tx,
    *,
    state: Annotated[
        Literal["all", "current", "out_of_date", "source_unloaded", "broken"],
        Doc("Only links in this state"),
    ] = "all",
    offset: Offset = 0,
    limit: PageLimit = 50,
) -> LinkList:
    """List the WAVE-linked features of a part in timeline order with source and link state.
    broken: the source is gone or the link was cut; source_unloaded: open the source part to
    check it; out_of_date: null where NX cannot tell. counts covers every link of the part.
    Repair or cut a link with nx_edit_wave_link."""
    links = [f for f in kfeatures.timeline(tx.part) if link_kind(tx, f) is not None]
    tx.scale_budget(len(links))
    rows = [link_row(tx, f) for f in links]
    counts = {name: sum(r["state"] == name for r in rows) for name in STATES}
    chosen = rows if state == "all" else [r for r in rows if r["state"] == state]
    items, page = result.page(chosen, offset, limit)
    return {"items": items, "counts": counts, "page": page}
