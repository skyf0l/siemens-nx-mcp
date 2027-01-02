"""Part lifecycle (tool-surface 3.2): create, open, activate, list, save, close.

Ownership (gate 6): a part the agent creates or opens (not already loaded) is
the agent's; saving or closing any other part needs the engineer's grant
(``tx.require_owned``). Parts outside the workspace are refused first, since
no grant can help there. Engineer parts (``core/busy.py``: not created or opened by an
agent call) are never closed or activated, and saved only when granted
(``NX_ENGINEER_PART``, development mode included); reusing one with nx_open_part never
shows it. NX names parts by file basename, so a new file name a
loaded part already uses is refused before NX acts (``NX_NAME_CONFLICT``).

Closing an assembly also closes the component parts only the assembly brought in
(``unload_components``, default true): parts its open or its component calls loaded.
A part a call created or opened by name (nx_create_part, nx_open_part, an import's new
part: ``kit.parts.explicit``) stays loaded until it is closed itself, and so does every
part the engineer loaded. A component part is kept (``kept_components`` with the reason)
when it was created or opened by name, the agent did not load it, another loaded
assembly uses it, it was the work or display part before the call, it has unsaved
changes (never saved or discarded implicitly), or a call worked in it after the assembly
was loaded, within the busy time (``core/busy.py``).

Tabs (``kit.parts.present``): every part NX MCP displays gets its own NX window tab; no
call replaces the part of another tab. The engineer tab guard: while the displayed part
is the engineer's (``kit.parts.engineer_tab``), create, open and activate never leave an
agent part active and never change the work part, whatever ``display`` and ``work``
say: ``display`` true gives the part its own tab behind the engineer's, else it stays in
the background, and an ``NX_NOTE`` says where it is and that calls reach it by ``part``.
Otherwise, while the agent has one part loaded, create, open and activate leave its tab
active as before; with two or more agent parts loaded, nx_create_part does not display
the new part and nx_open_part / nx_activate_part give it its tab but bring the tab
active before back, unless the call passes ``display`` true. ``work`` without display
makes the part the work part only where NX allows it (a component of the display part);
elsewhere the work part stays and a note says so (calls reach the part by ``part``).

Parallel agents (``core/busy.py``): ``nx_close_part`` and ``nx_activate_part`` refuse
(``NX_PART_BUSY``) a part another agent's MCP connection loaded (the sidecar's ``caller``
key), and ``nx_close_part`` a part whose unsaved changes from the last 300 s it would
discard while a call worked in it within 30 s, when several agents share the caller's
connection; ``force`` goes ahead. On such a shared connection ``nx_activate_part`` with
``display`` true refuses the same busy part (it would take its tab). ``nx_open_part``
reusing another agent's part never shows it. A save never warns: it loses no one's work. A close keeps NX's undo marks (``_saving.close_part``; closing the active tab brings the
most recently active remaining tab back); undo does not cross it.

Parts are named by ref, workspace path or file name (``LoadedPart``) wherever a loaded
part is meant: close, save, activate. ``nx_activate_part`` only shows a part: calls
target their part by refs or the ``part`` key, never by activation. A new file name a
loaded part uses (another agent's too) is refused with a unique name suggested.
"""

from __future__ import annotations

import contextlib
import difflib
import re
from pathlib import Path
from typing import Annotated, TypedDict

from nx_mcp.core import busy
from nx_mcp.core import marks as undo_marks
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import REF_PATTERN, Doc, Offset, PageLimit, PathTo, Text, Units
from nx_mcp.domains.parts_files import _saving
from nx_mcp.kit import files, parts, readback, result
from nx_mcp.kit import units as kit_units

TEMPLATES = {"mm": "model-plain-1-mm-template.prt", "in": "model-plain-1-inch-template.prt"}
# A Doc placed before PathTo/RefTo wins over their generic "Workspace path"/"Ref: part".
PartPath = Annotated[
    str, Doc("New .prt file path (not a folder), e.g. 'proj/plate.prt'"), PathTo("new", ".prt")
]
# A ref, or a loaded part's file (matched against the loaded parts only; nothing is read).
LoadedPart = Annotated[
    str, Text(260), Doc("Ref 'p:N' from nx_list_parts, or a loaded part's workspace path or name")
]
Force = Annotated[bool, Doc("Go ahead although another agent may be working in it")]
# Save-as target. "replace" lets the part's own file through gate 2 (an in-place save);
# any other existing file is refused in the handler: save-as never overwrites.
SaveAsPath = Annotated[
    str, Doc("New .prt to save as; omit to save in place"), PathTo("replace", ".prt")
]
REF_HINT = "Use the part's current ref from nx_list_parts; a reopened part gets a new ref"
LISTED = 5  # loaded parts a not-found error names (loaded_count has them all)
WORK_DOC = (
    "Also make it the work part; NX allows it only when shown or a component of the shown part"
)
TAB_DOC = "Only when the engineer asks to see the part (true: its own NX tab); calls never need it"


class PartData(TypedDict):
    part: result.Row
    path: str
    units: str
    work: bool
    display: bool


class CreateData(PartData):
    saved: Annotated[bool, Doc("false: the file is written by the first save")]


class UnloadedComponent(TypedDict, total=False):
    component: str
    file: str | None
    nx_code: int | None
    reason: str


class OpenData(PartData, total=False):
    already_loaded: bool
    components_loaded: int
    components_checked: int
    components_missing: int
    unloaded_components: Annotated[
        list[UnloadedComponent], Doc("Components NX did not load: the file and NX's reason")
    ]
    modified_on_load: bool  # true: NX marked the part modified while loading it


class PartRow(TypedDict):
    part: result.Row
    path: str
    units: str
    work: bool
    display: bool
    modified: bool
    owned: bool


class PartsData(TypedDict):
    items: list[PartRow]
    page: dict


class SaveData(TypedDict, total=False):
    part: result.Row
    path: str
    saved: Annotated[bool, Doc("false: no unsaved changes, the file was left as it is")]
    saved_as: bool
    saved_files: list[str]
    changed_files: list[str]
    other_modified_parts: Annotated[
        list[result.Row], Doc("Up to 5 other loaded parts left unsaved, the caller's first")
    ]
    other_modified_count: Annotated[int, Doc("All other loaded parts left with unsaved changes")]
    verified_parts: Annotated[int, Doc("Loaded parts whose files were checked unchanged")]
    updated_views: list[result.Row]  # out-of-date drawing views updated before the save


class KeptPart(TypedDict):
    part: result.Row
    path: str
    reason: str


class CloseData(TypedDict, total=False):
    closed: list[result.Row]
    closed_count: int
    remaining_count: int
    saved: bool
    unloaded_components: list[result.Row]
    kept_components: list[KeptPart]
    undo_marks: Annotated[str, Doc("kept, or dropped (NX's plain close)")]
    displayed: Annotated[result.Row, Doc("The part shown in place of the closed one")]


def _row(tx, part) -> result.Row:
    return tx.ref(part, "part")


def _rel(tx, path) -> str:
    return files.relative(path, tx.workspace.root)


def _state(tx, part) -> PartData:
    session_parts = tx.session.Parts
    return {
        "part": _row(tx, part),
        "path": _rel(tx, parts.file_of(part)),
        "units": kit_units.part_units(tx, part),
        "work": parts.same_part(session_parts.Work, part),
        "display": parts.same_part(session_parts.Display, part),
    }


def _report_units(tx, part=None) -> None:
    """Make the envelope's units block describe ``part`` (the part a create, open or
    activate is about, whether or not it became the work part), else the work part this
    call left (gate 9 read the units of the work part before the call)."""
    part = part if part is not None else tx.session.Parts.Work
    tx.units["length"] = kit_units.part_units(tx, part) if part is not None else None


def _loaded_rows(tx, limit: int = LISTED, near: str | None = None) -> list[dict]:
    """Rows of up to ``limit`` loaded parts, the caller's own first (not the engineer's,
    not another agent's), then the names closest to ``near``; ``_loaded_details`` adds
    the count."""
    loaded = list(tx.session.Parts)
    wanted = Path(near).stem.casefold() if near else ""

    def rank(p) -> tuple[bool, float]:
        try:
            foreign = _foreign(tx, p) is not None
        except Exception:
            foreign = True
        stem = Path(parts.file_of(p)).stem.casefold()
        return foreign, -difflib.SequenceMatcher(None, wanted, stem).ratio() if wanted else 0.0

    rows = []
    for p in sorted(loaded, key=rank)[:limit]:
        with contextlib.suppress(Exception):
            rows.append({**tx.ref(p, "part"), "path": _rel(tx, parts.file_of(p))})
    return rows


def _loaded_details(tx, details: dict, near: str | None = None) -> None:
    """``loaded_parts`` (at most ``LISTED``, the caller's first, then the closest names)
    and ``loaded_count`` (all)."""
    details.setdefault("loaded_parts", _loaded_rows(tx, near=near))
    details.setdefault("loaded_count", len(list(tx.session.Parts)))


def resolve_part(tx, ref: str, field: str = "/part"):
    """The loaded part ``ref`` names. A stale or unknown part ref fails with a hint to
    nx_list_parts, ``details.loaded_parts`` (the current refs, at most ``LISTED``, the
    caller's first) and ``details.loaded_count``."""
    try:
        return tx.resolve(ref, "part")
    except NXError as error:
        if error.category in ("stale_reference", "not_found"):
            error.hint = REF_HINT
            error.field = error.field or field
            with contextlib.suppress(Exception):
                _loaded_details(tx, error.details)
        raise


def loaded_part(tx, text: str, field: str = "/part"):
    """The loaded part a ref, workspace path or file name names. A path is matched against
    the loaded parts' files; a bare file name (``plate`` or ``plate.prt``) against their
    file names, which NX keeps unique."""
    if re.match(REF_PATTERN, text):
        return resolve_part(tx, text, field)
    # "B.V2" is a part named B.V2, not a file of type ".V2": only ".prt" is a suffix here.
    name = text if Path(text).suffix.casefold() == ".prt" else text + ".prt"
    try:
        target = Path(tx.workspace.resolve(name))
    except Exception as error:
        reserved = any(p.casefold() == ".nx-mcp" for p in Path(name).parts)
        fail(
            "NX_PATH_RESERVED" if reserved else "NX_PATH_OUTSIDE_WORKSPACE",
            f"{field}: {error}",
            field=field,
            details={"path": text},
        )
    part = parts.loaded(tx, target)
    if part is None and len(Path(name).parts) == 1:
        key = name.casefold()
        named = [p for p in tx.session.Parts if Path(parts.file_of(p)).name.casefold() == key]
        part = named[0] if len(named) == 1 else None
    if part is None:
        details: dict = {"path": text}
        _loaded_details(tx, details, near=text)
        fail(
            "NX_NOT_FOUND",
            f"{field}: no loaded part has the file {text!r}",
            field=field,
            hint="nx_list_parts lists the loaded parts with their refs and paths",
            details=details,
        )
    return part


def _closed_already(tx, text: str) -> bool:
    """Whether ``text`` names a workspace part file that exists on disk and that no loaded
    part has: closing it is already done ("not found" only invites the same close
    again); a ref, a missing file or a path outside the workspace stays an error
    (``loaded_part`` reports it)."""
    if re.match(REF_PATTERN, text):
        return False
    name = text if Path(text).suffix.casefold() == ".prt" else text + ".prt"
    try:
        target = Path(tx.workspace.resolve(name))
    except Exception:
        return False
    if not target.is_file() or parts.loaded(tx, target) is not None:
        return False
    if len(Path(name).parts) == 1:  # a bare file name also matches a loaded part elsewhere
        key = name.casefold()
        if any(Path(parts.file_of(p)).name.casefold() == key for p in tx.session.Parts):
            return False
    return True


def _discard(tx, part) -> None:
    """Close a part this call created after a later step failed (cleanup)."""
    try:
        _saving.close_part(tx, part, save=False, retain=False, barrier=False)
    except Exception as error:
        tx.non_undoable(f"the new part could not be closed again: {error}")


def _check_active(tx, part, *, work: bool, display: bool, kept=None) -> None:
    """Read back the work and display parts a call meant to leave (``kept``: the part
    whose tab must still be the active one, e.g. the engineer's)."""
    session_parts = tx.session.Parts
    if kept is not None:
        readback.expect(parts.same_part(session_parts.Display, kept), "active_tab")
    if work:
        readback.expect(parts.same_part(session_parts.Work, part), "work_part")
    if display:
        readback.expect(parts.same_part(session_parts.Display, part), "display_part")


def new_part(tx, target: Path, units: str, *, display: bool | None = True):
    """Create and load a new part at ``target`` (NX writes it on first save); with
    ``display`` show it in its own NX tab as the work and display part, else leave both
    as they were. ``display`` None: shown only while it is the agent's only part
    (``kit.parts.crowded``). Under the engineer tab guard (``kit.parts.engineer_tab``)
    nothing is shown: ``display`` true gives it a tab behind the engineer's. The part
    counts as created by name (``kit.parts.explicit``).

    ``FileNew`` never displays the part itself (``MakeDisplayedPart`` false): a
    displaying ``FileNew`` drops every NX undo mark, ``parts.activate`` keeps them. The
    caller has checked the name (``parts.check_new_name``). A failed read-back closes
    the new part again, so nothing is left loaded, and the folders it made are removed.
    """
    made = _missing_parents(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        return _new_part(tx, target, units, display)
    except BaseException:
        for folder in made:  # deepest first; only empty ones go
            with contextlib.suppress(OSError):
                folder.rmdir()
        raise


def _new_part(tx, target: Path, units: str, display: bool | None):
    before = {int(p.Tag) for p in tx.session.Parts}
    builder = None
    created = None
    try:
        with native(default="NX_SAVE_FAILED"):
            builder = tx.session.Parts.FileNew()
            builder.TemplateFileName = TEMPLATES[units]
            builder.Units = (
                tx.nx.Part.Units.Millimeters if units == "mm" else tx.nx.Part.Units.Inches
            )
            builder.NewFileName = str(target)
            builder.MakeDisplayedPart = False
            builder.DisplayPartOption = tx.nx.DisplayPartOption.AllowAdditional
            created = builder.Commit()
    finally:
        if builder is not None:
            with contextlib.suppress(Exception):
                builder.Destroy()
    part = created if created is not None and hasattr(created, "FullPath") else None
    part = part or next((p for p in tx.session.Parts if int(p.Tag) not in before), None)
    try:
        readback.expect(part is not None, "created", path=str(target))
        readback.expect(
            parts.same_file(parts.file_of(part), target), "path", actual=parts.file_of(part)
        )
        engineer = parts.engineer_tab(tx)
        if engineer is not None:
            if display:
                parts.tab_behind(tx, part)
            display = False
        elif display is None:
            display = not parts.crowded(tx, part)
        if display:
            parts.activate(tx, part)
        actual = kit_units.part_units(tx, part)
        readback.expect(actual == units, "units", actual=actual)
        _check_active(tx, part, work=bool(display), display=bool(display), kept=engineer)
    except Exception:
        if part is not None:
            _discard(tx, part)
        raise
    parts.explicit(tx, part)
    return part


@tool(
    target="creates",
    effect="file",
    label="Create part",
    summary=lambda a, say: (
        f"Create part {say('path')} in {a.get('units') or 'mm'}"
        + (", not displayed" if a.get("display") is False else "")
    ),
    keywords=(
        "new part",
        "file new",
        "blank part",
        "create prt",
        "start model",
        "new assembly",
        "assembly part",
        "create assembly",
    ),
    cost="heavy",
    example={"path": "projects/demo/base.prt", "units": "mm"},
)
def nx_create_part(
    tx: Tx,
    *,
    path: PartPath,
    units: Units = "mm",
    display: Annotated[bool, Doc(TAB_DOC)] | None = None,
) -> CreateData:
    """Create a new workspace part and load it. Calls reach it by part (its file name)
    without showing it; it never takes the engineer's active NX tab. Missing folders are
    created and a missing .prt is added; the file is written by the first save (saved
    false until then)."""
    target = Path(path)
    with tx.checks():
        parts.check_new_name(tx, target)
    engineer = parts.engineer_tab(tx)
    part = new_part(tx, target, units, display=display)
    tx.worked_in = part
    files.note_written(tx, target)  # written by its first save: nx_delete_file may delete it
    if engineer is not None:
        guarded = parts.Presented(False, False, engineer, True)
        tx.warn("NX_NOTE", parts.shown_note(tx, part, guarded))
    _report_units(tx, part)
    return {**_state(tx, part), "saved": False}


@tool(
    target="creates",
    effect="session",
    label="Open part",
    summary="Open part {path}",
    keywords=("open file", "load part", "reuse part", "open assembly", "load components"),
    cost="heavy",
    example={"path": "projects/demo/base.prt"},
)
def nx_open_part(
    tx: Tx,
    *,
    path: Annotated[str, Doc("Workspace .prt path"), PathTo("read", ".prt")],
    work: bool = True,
    display: Annotated[bool, Doc(TAB_DOC)] | None = None,
    load_components: Annotated[bool, Doc("Fully load every component prototype")] = False,
) -> OpenData:
    """Open a workspace .prt, or reuse it if loaded. Calls reach it by part (its file
    name) without showing it, never taking the engineer's NX tab. A reopened part gets a
    new ref; components NX cannot load are listed (unloaded_components)."""
    source = Path(path)
    with tx.checks():
        part = parts.loaded(tx, source)
        if part is None:
            parts.check_new_name(tx, source)
    already = part is not None
    if already and _foreign(tx, part):
        return _reused_foreign(tx, part, load_components=load_components)
    failed: list[dict] = []
    if part is None:
        with native(), parts.loading_as_saved(tx):  # components: from their saved folders
            part, status = tx.session.Parts.OpenBase(str(source))
        failed = parts.load_failures(status, tx)
        if status is not None and hasattr(status, "Dispose"):
            with contextlib.suppress(Exception):
                status.Dispose()
        if part is None:  # NX refused the file itself: its status says why
            own = [f for f in failed if f["file"].casefold() == source.name.casefold()]
            first = (own or failed or [{}])[0]
            fail(
                "NX_NOT_LOADED",
                f"NX did not open {source.name}: {first.get('reason') or 'no reason given'}",
                field="/path",
                hint="A loaded assembly may hold the part this file replaced: close the "
                "assemblies that use it (nx_list_parts) and open it again",
                details={"nx_code": first.get("nx_code"), "unloaded": failed[:20]},
            )
    tx.worked_in = part
    parts.explicit(tx, part)
    shown = parts.present(tx, part, work=work, display=display)
    loaded_count = None
    if load_components:
        loaded_count, failed = parts.load_all(tx, part)
    _check_active(tx, part, work=shown.work, display=shown.active, kept=shown.kept)
    _note_shown(tx, part, shown, once=display is not True)
    _report_units(tx, part)
    out: OpenData = {**_state(tx, part), "already_loaded": already}
    if loaded_count is not None:
        out["components_loaded"] = loaded_count
        out["components_checked"] = loaded_count + len(failed)
        out["components_missing"] = len(failed)
    if failed:
        out["unloaded_components"] = failed[:50]  # type: ignore[typeddict-item]
        clashes = sum(1 for row in failed if row.get("loaded_from"))
        why = (
            f"{clashes} of them have the file name of a part already loaded from another "
            "folder (unloaded_components[].loaded_from): close those and open it again"
            if clashes
            else "NX looked in the folder each was saved in and under the assembly's "
            "folder. Check the files with nx_list_files"
        )
        tx.warn(
            "NX_UPDATE_WARNING",
            f"The part opened, but NX did not load {len(failed)} component part(s) (see "
            f"unloaded_components): {why}",
        )
    if not already and bool(getattr(part, "IsModified", False)):
        _note_modified_on_load(tx, part, out)
    return out


def _foreign(tx, part) -> str | None:
    """``engineer`` or ``other_agent`` when ``part`` is not the caller's to show, else
    None."""
    if busy.engineer(tx.services, part):
        return "engineer"
    return "other_agent" if busy.other_agent(tx.services, part, tx.caller) else None


def _reused_foreign(tx, part, *, load_components: bool = False) -> OpenData:
    """nx_open_part of a file the engineer or another agent has loaded: no tab or work part
    changes, and a note says whose it is and how calls reach it. ``load_components`` still
    loads its components: that changes NX's session, never the part."""
    whose = "the engineer's" if _foreign(tx, part) == "engineer" else "another agent's"
    name = Path(str(parts.file_of(part))).name
    tx.warn(
        "NX_NOTE",
        f"{name} is already loaded as {whose} part: it stays as it is (no tab or work part "
        f'change). Read it with "part": "{name}"; to change it, save a copy of your own',
    )
    _report_units(tx, part)
    out: OpenData = {**_state(tx, part), "already_loaded": True}
    if load_components:
        out["components_loaded"], failed = parts.load_all(tx, part)
        out["components_checked"] = out["components_loaded"] + len(failed)
        out["components_missing"] = len(failed)
        if failed:
            out["unloaded_components"] = failed[:50]  # type: ignore[typeddict-item]
    return out


NOTED = "_shown_notes"  # Services attribute: active tabs an open's note already named


def _note_shown(tx, part, shown, *, once: bool = False) -> None:
    """Say where an opened part is when it is neither the active tab nor the work part
    (the engineer tab guard, another tab kept active, work refused by NX): where it is and
    that calls reach it by ``part``. ``once``: only the first open that keeps a given
    agent tab active says so in this session (later opens would repeat the same news); the
    engineer tab guard is said every time."""
    if shown.active or shown.work:
        return
    if once and not shown.engineer:
        with contextlib.suppress(Exception):
            noted = tx.services.__dict__.setdefault(NOTED, set())
            key = tx.services.part_key(shown.kept) if shown.kept is not None else ""
            if key in noted:
                return
            noted.add(key)
    tx.warn("NX_NOTE", parts.shown_note(tx, part, shown))


def _note_modified_on_load(tx, part, out: OpenData) -> None:
    """NX can mark a part modified while loading it (an update on load: assembly
    constraints solved again, component positions or drawing views brought up to date);
    the open itself changed nothing. Said, never refused (an agent read modified: true
    right after its own open and took it for an edit)."""
    out["modified_on_load"] = True
    tx.warn(
        "NX_NOTE",
        f"NX marked {Path(str(parts.file_of(part))).name} modified "
        "while loading it (NX updated it on load); this call changed nothing. Save it to "
        "keep NX's update, or close it with save false to leave the file as it is",
    )


@tool(
    target="arg:part",
    effect="session",
    label="Activate part",
    summary="Show part {part}",
    keywords=(
        "switch part",
        "work part",
        "display part",
        "make work",
        "change part",
        "show part",
    ),
    cost="light",
    example={"part": "housing"},
)
def nx_activate_part(
    tx: Tx,
    *,
    part: LoadedPart,
    work: Annotated[bool, Doc(WORK_DOC)] = True,
    display: Annotated[bool, Doc(TAB_DOC)] | None = None,
    force: Force = False,
) -> PartData:
    """Show a loaded part in its own NX tab for the engineer. Not needed to work in it:
    calls reach parts by refs or the part key. With other agent parts loaded only display
    true brings its tab to the front; a call that changes nothing says so (NX_NO_EFFECT).
    Never takes the engineer's active tab or part; another agent's part only with force."""
    if not work and display is False:
        fail("NX_INVALID_ARGUMENT", "Set work or display (or both)", field="/work")
    with tx.checks():
        target = loaded_part(tx, part)
        busy.refuse_activate(tx.services, target, tx.caller, force=force)
        if display is True and not force:
            _refuse_shared(tx, target)
    engineer = parts.engineer_tab(tx) is not None
    if display is None and engineer:
        display = True  # the guard: its own tab behind the engineer's, never active
    before = _shown_state(tx, target)
    shown = parts.present(tx, target, work=work, display=display)
    _check_active(tx, target, work=shown.work, display=shown.active, kept=shown.kept)
    if _shown_state(tx, target) == before and not (shown.active or shown.work):
        _no_effect(tx, target, shown, display=display)
    elif not shown.active and not shown.work:
        # A tab was given (behind the active one): say so, and why work did not apply.
        why = f" The work part did not change: {_why(shown, display)}." if work else ""
        tx.warn("NX_NOTE", parts.shown_note(tx, target, shown) + why)
    _report_units(tx, target)
    return _state(tx, target)


def _refuse_shared(tx, part) -> None:
    """``display`` true on a shared connection (several agents behind one MCP connection,
    no identity telling them apart): a part with unsaved changes a call made and worked in
    recently (``busy.facts``, as a close) may be another agent's, so bringing its tab to
    the front is refused without ``force``; reading it needs no activation."""
    found = busy.facts(tx.services, part, tx.caller, save=False)
    if found is None or found.get("reason") != "recent_change":
        return
    name = found["part"]
    fail(
        "NX_PART_BUSY",
        f"{name} has unsaved changes a call made {found['changed_seconds_ago']:.0f} s ago. "
        f"Several agents share this MCP connection, so NX MCP cannot tell whether {name} "
        "is yours",
        field="/part",
        hint=f'If {name} is yours, repeat with force: true; reading it needs no activation: "part": "{name}"',
        details={**found, "action": "activate"},
    )


def _shown_state(tx, part) -> tuple[bool, bool, bool]:
    """(display part, work part, has an NX tab) of ``part``."""
    session_parts = tx.session.Parts
    return (
        parts.same_part(session_parts.Display, part),
        parts.same_part(session_parts.Work, part),
        parts.has_tab(tx, part),
    )


def _why(shown, display: bool | None) -> str:
    """Why an activation left the part out of the active tab and not the work part."""
    if shown.engineer:
        return "the engineer's tab stays active, so no agent part is brought to the front"
    if display is False:
        return (
            "NX makes a part the work part only when it is displayed or a component of the "
            "displayed part; pass display true to show it"
        )
    return "with two or more agent parts loaded only display true brings its tab to the front"


def _no_effect(tx, part, shown, *, display: bool | None) -> None:
    """nx_activate_part that left NX as it was: ``not_applicable`` and an ``NX_NO_EFFECT``
    warning saying why and what would change it (an ok, committed reply that changes
    nothing reads as success)."""
    tx.outcome = "not_applicable"
    tx.warn(
        "NX_NO_EFFECT",
        f"Nothing changed: {_why(shown, display)}. {parts.shown_note(tx, part, shown)}",
    )


@tool(
    effect="read",
    label="List loaded parts",
    summary=lambda a, say: (
        "List "
        + {True: "modified ", False: "saved "}.get(a.get("modified"), "")
        + ("active " if a.get("active_only") else "")
        + "parts in NX"
    ),
    keywords=("open parts", "loaded parts", "session parts", "modified parts", "part list"),
    cost="light",
    example={"modified": True},
)
def nx_list_parts(
    tx: Tx,
    *,
    path_prefix: Annotated[str, Text(260), Doc("Workspace-relative or absolute path start")]
    | None = None,
    modified: Annotated[bool, Doc("Only modified (true) or unmodified (false) parts")]
    | None = None,
    active_only: Annotated[bool, Doc("Only the work and display parts")] = False,
    offset: Offset = 0,
    limit: PageLimit = 20,
) -> PartsData:
    """List the loaded parts: file, units, work/display state, modified flag and owned (the
    agent may save or change it)."""
    session_parts = tx.session.Parts
    work, display = session_parts.Work, session_parts.Display
    needle = (path_prefix or "").replace("\\", "/").casefold()
    found = []
    for p in session_parts:
        full = parts.file_of(p)
        rel = _rel(tx, full)
        if needle and not any(
            text.replace("\\", "/").casefold().startswith(needle) for text in (rel, full)
        ):
            continue
        if modified is not None and bool(p.IsModified) != modified:
            continue
        active = parts.same_part(p, work) or parts.same_part(p, display)
        if active_only and not active:
            continue
        found.append(p)
    selected, page = result.page(found, offset, limit)
    items: list[PartRow] = [
        {
            "part": _row(tx, p),
            "path": _rel(tx, parts.file_of(p)),
            "units": kit_units.part_units(tx, p),
            "work": parts.same_part(p, work),
            "display": parts.same_part(p, display),
            "modified": bool(p.IsModified),
            "owned": bool(tx.services.owns(p)),
        }
        for p in selected
    ]
    return {"items": items, "page": page}


def _save_summary(args, say) -> str:
    what = say("part") if args.get("part") else "work part"
    return f"Save {what} as {say('path')}" if args.get("path") else f"Save {what}"


def _missing_parents(path: Path) -> list[Path]:
    """The folders above ``path`` that do not exist yet, deepest first."""
    out = []
    folder = path.parent
    while not folder.exists() and folder != folder.parent:
        out.append(folder)
        folder = folder.parent
    return out


def _save_as(tx, target, destination: Path) -> list:
    """Native Save As of ``target`` to ``destination``; returns the rows of the
    out-of-date drawing views updated first. A refusal that left the part and the disk as
    they were is not partial (folders this call made are removed again)."""
    made = _missing_parents(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    before = parts.file_of(target)
    with parts.saving(tx, target) as views:
        updated = [tx.ref(v, "drawing_view") for v in views]
        try:
            with native(default="NX_SAVE_FAILED"):
                status = target.SaveAs(str(destination))
        except NXError as error:
            try:
                unchanged = parts.same_file(parts.file_of(target), before) and not (
                    destination.exists()
                )
            except Exception:
                unchanged = False
            if not unchanged:
                tx.non_undoable("native NX save as")
                raise
            for folder in made:
                with contextlib.suppress(OSError):
                    folder.rmdir()
            error.hint = (
                "Nothing was saved. Choose a new .prt name no loaded part uses, or omit path "
                "to save the part in place"
            )
            raise
        tx.non_undoable("native NX save as")
        if status is not None and hasattr(status, "Dispose"):
            with contextlib.suppress(Exception):
                status.Dispose()
    return updated


@tool(
    target="arg:part",
    effect="file",
    label="Save part",
    summary=_save_summary,
    keywords=("save", "save as", "write part", "store part", "save copy"),
    cost="heavy",
    example={"path": "projects/demo/base_v2.prt"},
)
def nx_save_part(
    tx: Tx,
    *,
    part: LoadedPart | None = None,
    path: SaveAsPath | None = None,
) -> SaveData:
    """Save a loaded part (default the work part) in place, or as a new .prt (path).
    Save-as moves the loaded part and its ref to the new file; the old file stays. Never
    overwrites; expires NX undo marks; updates out-of-date drawing views first. A part
    without unsaved changes is left as it is (saved false)."""
    with tx.checks():
        target = loaded_part(tx, part) if part else tx.part
        field = "/part" if part else None
        if path is not None and parts.same_file(parts.file_of(target), path):
            path = None  # the part's own file: save it in place
        parts.in_workspace(tx, target, field=field, allow_unsaved=path is not None)
        busy.refuse_engineer(tx.services, target, "save", field=field)
        tx.require_owned(target, field=field)
        if path is not None:
            if Path(path).exists():
                free = parts.shown_path(tx, parts.unique_name(tx, path, ignore=target))
                fail(
                    "NX_ALREADY_EXISTS",
                    "/path: a file already exists there; save-as never overwrites",
                    field="/path",
                    hint=f"Choose a new .prt path such as '{free}', or omit path to save the "
                    "part in place",
                    details={"path": _rel(tx, path), "suggested_path": free},
                )
            parts.check_new_name(tx, path, ignore=target)
    if path is None and parts.unchanged_on_disk(target):
        tx.outcome = "not_applicable"  # nothing written: the file and undo marks stay
        tx.warn(
            "NX_NO_EFFECT",
            f"{Path(parts.file_of(target)).name} has no unsaved changes: its file was left as "
            "it is (nothing written; undo marks kept)",
        )
        return {
            "part": _row(tx, target),
            "path": _rel(tx, parts.file_of(target)),
            "saved": False,
            "saved_files": [],
            "changed_files": [],
        }
    tx.warn("NX_NOTE", "Saving expires NX undo marks and checkpoints")
    if path is None:
        audit = _saving.verified_save(tx, target)
        undo_marks.own_save(tx.services, tx.services.part_key(target))
        saved: SaveData = {
            "part": _row(tx, target),
            "path": _rel(tx, parts.file_of(target)),
            "saved": True,
            **audit,
        }
        return saved
    destination = Path(path)
    updated = _save_as(tx, target, destination)
    files.note_written(tx, destination)
    undo_marks.own_save(tx.services, tx.services.part_key(target))
    readback.expect(
        parts.same_file(parts.file_of(target), destination),
        "save_as",
        actual=parts.file_of(target),
    )
    readback.expect(destination.is_file(), "save_as_file", path=_rel(tx, destination))
    readback.expect(not target.IsModified, "save_as_modified")
    out: SaveData = {
        "part": _row(tx, target),
        "path": _rel(tx, destination),
        "saved": True,
        "saved_as": True,
        "saved_files": [_rel(tx, destination)],
    }
    if updated:
        out["updated_views"] = updated
        _saving.note_updated(tx, updated)
    return out


def _close_summary(a, say) -> str:
    what = str(a.get("part") or "")
    what = say("part") if re.match(REF_PATTERN, what) else Path(what).name or what
    return (
        f"Close {what}"
        + (", saving it" if a.get("save") else " without saving")
        + (" (forced)" if a.get("force") else "")
    )


@tool(
    target="arg:part",
    effect="session",
    label="Close part",
    summary=_close_summary,
    keywords=("close", "unload part", "close file", "discard part", "close without saving"),
    cost="heavy",
    example={"part": "p:1", "save": False},
)
def nx_close_part(
    tx: Tx,
    *,
    part: LoadedPart,
    save: Annotated[bool, Doc("true saves first, false discards changes; required if modified")]
    | None = None,
    unload_components: Annotated[
        bool, Doc("Also close the unused, unmodified component parts only it brought in")
    ] = True,
    force: Force = False,
) -> CloseData:
    """Close one loaded part by ref, workspace path or file name (never implicitly the work
    part). With unsaved changes, save (true or false) is required. Never the engineer's
    part; refused while an assembly uses it or another agent may work in it (force).
    Unused parts only it brought in close too. A workspace file not loaded: nothing to do."""
    with tx.checks():
        if _closed_already(tx, part):
            tx.warn("NX_NO_EFFECT", f"{part} is not loaded in NX: there is nothing to close")
            return {"closed": [], "closed_count": 0, "saved": False,
                    "remaining_count": len(list(tx.session.Parts))}  # fmt: skip
        target = loaded_part(tx, part)
        field = "/part"
        parts.in_workspace(tx, target, field=field)
        busy.refuse_engineer(tx.services, target, "close", field=field)
        tx.require_owned(target, field=field)
        parents = parts.dependents(tx, target)
        if parents:
            fail(
                "NX_PART_IN_USE",
                "A loaded assembly uses this part; close the assembly first",
                field=field,
                hint="Close the assemblies in details.parent_assemblies with nx_close_part",
                details={"parent_assemblies": [_rel(tx, p) for p in parents]},
            )
        if save is None and bool(target.IsModified):
            fail(
                "NX_UNSAVED_PART",
                "The part has unsaved changes: give save=true to save them or save=false "
                "to discard them",
                field="/save",
                hint="Call nx_close_part again with save=true or save=false",
                details={
                    "part": _row(tx, target),
                    "path": _rel(tx, parts.file_of(target)),
                    "modified": True,
                },
            )
        busy.refuse_close(tx.services, target, tx.caller, save=bool(save), force=force)
    save = bool(save)
    since = busy.loaded_at(tx.services, target)  # components a call worked in since stay
    session_parts = tx.session.Parts
    active = {int(p.Tag) for p in (session_parts.Work, session_parts.Display) if p is not None}
    prototypes = _prototypes(target) if unload_components else []
    had_undo = undo_marks.has_undo_state(tx.services)
    _report_closed(tx, target)
    closed = _saving.close_part(tx, target, save=save)
    rows = list(closed["closed"])
    out: CloseData = {"saved": bool(save), "undo_marks": closed["undo_marks"]}
    if closed.get("displayed"):
        out["displayed"] = closed["displayed"]
    if closed["undo_marks"] == "dropped" and had_undo:
        tx.warn(
            "NX_NOTE",
            "NX's plain close dropped every undo mark: earlier operations can no longer be undone",
        )
    if prototypes:
        unloaded, kept = _unload_unused(tx, prototypes, active, since)
        rows += unloaded
        if unloaded:
            out["unloaded_components"] = unloaded
        if kept:
            out["kept_components"] = kept
    _report_units(tx)
    out["closed"] = rows
    out["closed_count"] = len(rows)
    out["remaining_count"] = len(list(tx.session.Parts))
    return out


class CloseAllData(TypedDict, total=False):
    closed: list[result.Row]
    closed_count: int
    kept: list[KeptPart]  # loaded under the folder and left loaded, with the reason
    remaining_count: int  # parts loaded in NX after the call, any folder
    saved: bool
    undo_marks: Annotated[str, Doc("kept, or dropped (NX's plain close)")]


@tool(
    target="none",
    effect="session",
    label="Close parts under a folder",
    summary=lambda a, say: (
        f"Close every part under {a.get('under')}"
        + (", saving them" if a.get("save") else " without saving")
    ),
    keywords=(
        "close all",
        "close folder",
        "close parts under",
        "unload project",
        "close everything",
    ),
    cost="heavy",
    example={"under": "projects/demo", "save": False},
)
def nx_close_parts(
    tx: Tx,
    *,
    under: Annotated[str, PathTo("dir"), Doc("Folder: every loaded part filed in it or below")],
    save: bool,
    force: Force = False,
) -> CloseAllData:
    """Close every loaded part filed under a workspace folder in one call, assemblies first.
    save true saves each, false discards every change (sub-assemblies a pose or arrangement
    marked modified too). Never the engineer's parts; another agent's only with force. Parts
    left loaded are in kept, with the reason."""
    with tx.checks():
        try:
            folder = Path(tx.workspace.resolve(under))
        except Exception as error:
            fail("NX_PATH_OUTSIDE_WORKSPACE", f"/under: {error}", field="/under",
                 details={"under": under})  # fmt: skip

    def inside(part) -> bool:
        try:
            Path(parts.file_of(part)).resolve().relative_to(folder.resolve())
            return True
        except Exception:
            return False

    kept: dict[int, KeptPart] = {}
    pending = [p for p in tx.session.Parts if inside(p)]
    for part in list(pending):
        try:
            tx.require_owned(part, field="/under")
            busy.refuse_close(tx.services, part, tx.caller, save=save, force=force,
                              field="/under")  # fmt: skip
        except NXError as error:
            kept[int(part.Tag)] = _kept(tx, part, error.message)
            pending.remove(part)
    had_undo = undo_marks.has_undo_state(tx.services)
    rows: list = []
    dropped = False
    progress = True
    while pending and progress:
        progress = False
        loaded = {int(p.Tag) for p in tx.session.Parts}
        for part in list(pending):
            if int(part.Tag) not in loaded:  # NX unloaded it with an assembly
                pending.remove(part)
                continue
            users = parts.dependents(tx, part)  # files of the loaded assemblies using it
            if users:  # its assemblies close first; one outside the call keeps it
                closing = [parts.file_of(q) for q in pending]
                if not any(parts.same_file(u, f) for u in users for f in closing):
                    kept[int(part.Tag)] = _kept(
                        tx, part, "used by a loaded assembly this call does not close: "
                        + ", ".join(_rel(tx, u) for u in users[:3]))  # fmt: skip
                    pending.remove(part)
                continue
            tx.checkpoint(len(rows), len(rows) + len(pending))
            closed = _saving.close_part(tx, part, save=save)
            rows += list(closed["closed"])
            dropped = dropped or closed["undo_marks"] == "dropped"
            pending.remove(part)
            progress = True
            loaded = {int(p.Tag) for p in tx.session.Parts}
    for part in pending:  # nothing closed in the last round: a loop of uses
        kept[int(part.Tag)] = _kept(tx, part, "could not be closed: its assemblies stay loaded")
    if dropped and had_undo:
        tx.warn("NX_NOTE", "NX's plain close dropped every undo mark: earlier operations can no "
                "longer be undone")  # fmt: skip
    if not rows and not kept:
        tx.warn("NX_NO_EFFECT", f"No loaded part is filed under {under}: nothing to close")
    _report_units(tx)
    out: CloseAllData = {
        "closed": rows,
        "closed_count": len(rows),
        "kept": list(kept.values()),
        "remaining_count": len(list(tx.session.Parts)),
        "saved": bool(save),
        "undo_marks": "dropped" if dropped else "kept",
    }
    return out


def _kept(tx, part, reason: str) -> KeptPart:
    return {"part": _row(tx, part), "path": _rel(tx, parts.file_of(part)), "reason": reason}


def _report_closed(tx, part) -> None:
    """``envelope.part`` names the closed part with the ref it had (gate 14 reads the
    call's target after the close, when NX no longer lists the part: its row would
    otherwise carry no id, or a fresh ref of a part that is gone)."""
    named = getattr(tx, "target", None)
    if named is None or named.key != tx.services.part_key(part):
        return
    with contextlib.suppress(Exception):
        named.closed = {"id": _row(tx, part).get("id"), "file": named.file}


def _prototypes(part) -> list:
    """The loaded component parts of ``part`` (every level), once each; none for a part
    whose structure NX did not load (it brought no components in)."""
    found: dict[int, object] = {}
    if not parts.structure_loaded(part):
        return []
    for component, _path in parts.components(part):
        prototype = getattr(component, "Prototype", None)
        if prototype is not None and hasattr(prototype, "Tag"):
            found.setdefault(int(prototype.Tag), prototype)
    return list(found.values())


def _created(tx, part) -> bool:
    """Created or opened by the agent (a part only granted by the engineer is not)."""
    created = getattr(tx.services, "created", None)
    return bool(created(part) if created is not None else tx.services.owns(part))


def _unload_unused(tx, prototypes, active, since: float = 0.0) -> tuple[list, list]:
    """Close the component parts a closed assembly left unused that only the assembly
    brought in; ``(closed rows, kept rows with the reason)``. Sub-assemblies go before
    their parts. A part created or opened by name (``kit.parts.is_explicit``) is kept, and
    so is a part a call worked in after ``since`` (the assembly's load) within the busy
    time (``core/busy.py``)."""
    loaded = {int(p.Tag) for p in tx.session.Parts}
    pending = [p for p in prototypes if int(p.Tag) in loaded]
    unloaded: list = []
    reasons: dict[int, str] = {}
    progress = True
    while pending and progress:
        progress = False
        for part in list(pending):
            tag = int(part.Tag)
            if tag not in {int(p.Tag) for p in tx.session.Parts}:
                pending.remove(part)  # NX unloaded it with an earlier close
                continue
            reason = None
            if not _created(tx, part):
                reason = "not created or opened by the agent"
            elif parts.is_explicit(tx, part):
                reason = "created or opened by name: it stays loaded until closed itself"
            elif tag in active:
                reason = "work or display part before the close"
            elif parts.dependents(tx, part):
                reasons[tag] = "used by another loaded assembly"
                continue  # a parent may close later in this loop
            elif bool(getattr(part, "IsModified", False)):
                reason = "unsaved changes: close it with save=true or save=false"
            else:
                reason = busy.component_reason(tx.services, part, since)
            if reason is None:
                known = {int(p.Tag) for p in prototypes}
                for nested in _prototypes(part):  # a sub-assembly's parts come next
                    if int(nested.Tag) not in known:
                        prototypes.append(nested)
                        pending.append(nested)
                try:
                    unloaded.extend(_saving.close_part(tx, part, save=False)["closed"])
                    progress = True
                except Exception as error:
                    reason = f"close failed: {error}"
            if reason is not None:
                reasons[tag] = reason
            pending.remove(part)
    still = {int(p.Tag) for p in tx.session.Parts}
    kept = [
        {"part": _row(tx, p), "path": _rel(tx, parts.file_of(p)), "reason": reasons[int(p.Tag)]}
        for p in prototypes
        if int(p.Tag) in still and int(p.Tag) in reasons
    ]
    return unloaded, kept
