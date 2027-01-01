"""Feature groups: folders of the Part Navigator that hold features.

A new group is made by UF ``CreateSetOfFeature`` (NXOpen has no builder for it); the rest
goes through ``Features.FeatureGroup``. Members keep their place in the timeline: nothing
is reordered. An emptied group is deleted with ``AllowDeleteMembers`` off, so its features
stay.
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FeatureRef, Items, Name
from nx_mcp.domains.modeling import common, tree
from nx_mcp.kit import args, readback, result

SHOW_MEMBERS = 0  # CreateSetOfFeature hide state: members stay listed under the group


class FeatureGroupData(TypedDict):
    group: Annotated[result.Row | None, Doc("None when the group was dissolved")]
    name: str | None
    members: list[result.Row]
    added: int
    removed: int


@tool(
    effect="model",
    label="Set feature group",
    summary=lambda a, say: (
        f"Group {say('features')}"
        if a.get("features")
        else ("Dissolve " + say("group") if a.get("features") == [] else "Rename " + say("group"))
    ),
    keywords=(
        "feature group",
        "folder",
        "organize part navigator",
        "group features",
        "ungroup",
        "structure model tree",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="light",
    previewable=True,
    invalidates="deleted",
    example={"name": "Mounting bosses", "features": ["f:4", "f:5"]},
)
def nx_set_feature_group(
    tx: Tx,
    *,
    group: Annotated[FeatureRef, Doc("An existing group; omit it to make a new one")] | None = None,
    name: Annotated[Name, Doc("Group name; needed for a new group")] | None = None,
    features: Annotated[
        list[FeatureRef], Items(0, tree.MAX_FEATURES), Doc("Its members from now on; [] dissolves")
    ]
    | None = None,
) -> FeatureGroupData:
    """Collect features in a named group of the Part Navigator, or change or dissolve one.
    features is the full member list: features left out leave the group, none is deleted or
    moved in the timeline. Suppress a whole group by giving it to nx_set_feature_suppression.
    nx_delete_objects on a group may delete its members too: dissolve it instead."""
    if group is None and (name is None or not features):
        missing = "name" if name is None else "features"
        fail("NX_INVALID_ARGUMENT", f"A new group needs {missing}", field=f"/{missing}")
    if group is not None and name is None and features is None:
        fail("NX_INVALID_ARGUMENT", "Give name or features to change the group", field="/features")
    if name is not None and features == []:
        fail("NX_INVALID_ARGUMENT", "features [] dissolves the group: omit name", field="/name")
    args.distinct("/features", features or [], "features")
    with tx.checks():
        held = None
        if group is not None:
            held = tree._feature(tx, group, "/group")
            if not is_group(held):
                fail("NX_WRONG_KIND", f"{tree.display_name(held)} is not a feature group",
                     field="/group")  # fmt: skip
        members = [tree._feature(tx, r, f"/features/{i}") for i, r in enumerate(features or [])]
        groups = [f for f in tx.part.Features if is_group(f)]
        for i, f in enumerate(members):
            if is_group(f):
                fail("NX_INVALID_ARGUMENT", "A group holds features, not other groups",
                     field=f"/features/{i}")  # fmt: skip
            owner = next((g for g in groups if g is not held and int(f.Tag) in _members(g)), None)
            if owner is not None:
                fail(
                    "NX_INVALID_ARGUMENT",
                    f"{tree.display_name(f)} already belongs to the group "
                    f"{tree.display_name(owner)}",
                    field=f"/features/{i}",
                    hint="Take it out of that group first (features without it)",
                    details={"group": tx.ref(owner, kind="feature")},
                )
    bodies = common.body_tags(tx)
    wanted = {int(f.Tag): f for f in members}
    own = 0 if held is None else int(held.Tag)
    if held is None:
        before: dict = {}
        with native(default="NX_BUILD_FAILED"):
            tag = tx.uf.Modeling.CreateSetOfFeature(
                str(name), list(wanted), len(wanted), SHOW_MEMBERS
            )
        held = next((f for f in tx.part.Features if int(f.Tag) == int(tag)), None)
        readback.expect(held is not None, "group", "NX made no feature group")
    else:
        before = _members(held)
        if features is not None:
            _exchange(held, before, wanted)
        if wanted or features is None:
            tx.modified(held, "feature")
    kept = [int(f.Tag) for f in tx.part.Features]
    lost = [tree.display_name(f) for t, f in {**before, **wanted}.items() if t not in kept]
    readback.expect(not lost, "members", "Grouping deleted features", features=lost)
    if features is not None and not wanted:
        _dissolve(tx, held, own, before, bodies)
        return {"group": None, "name": None, "members": [], "added": 0, "removed": len(before)}
    now = _members(held)
    if features is not None:
        readback.expect(set(now) == set(wanted), "members", "The group holds other features",
                        members=[tree.display_name(f) for f in now.values()])  # fmt: skip
    if name is not None:
        got = result.rename(tx, held, name)
        readback.expect(got.lower() == name.lower(), "name", f"NX named the group {got}")
    return {
        "group": tx.ref(held, kind="feature"),
        "name": tree.display_name(held),
        "members": [tx.ref(f, kind="feature") for f in now.values()],
        "added": len(set(now) - set(before)),
        "removed": len(set(before) - set(now)),
    }


def is_group(feature) -> bool:
    """A feature group (``Features.FeatureGroup``): the only feature with ``GetMembers``
    and the add and remove calls used here."""
    return hasattr(feature, "GetMembers") and hasattr(feature, "AddMembersWithRelocation")


def _members(group) -> dict:
    with native(default="NX_ERROR"):
        return {int(f.Tag): f for f in group.GetMembers() or []}


def _exchange(group, before, wanted) -> None:
    """Make ``wanted`` the group's members without moving any in the timeline."""
    out = [f for t, f in before.items() if t not in wanted]
    into = [f for t, f in wanted.items() if t not in before]
    with native(default="NX_BUILD_FAILED"):
        if out and not wanted:
            group.RemoveAllMembers()
        elif out:
            group.NewRemoveMembers(out, False)
        if into:
            group.AddMembersWithRelocation(into, False, False)


def _dissolve(tx, group, own, before, bodies) -> None:
    """Delete the emptied group alone (tag ``own``; NX may already have dropped it with its
    last member); every former member and body must survive."""
    if own in {int(f.Tag) for f in tx.part.Features}:
        readback.expect(not _members(group), "members", "NX left features in the group")
        with native(default="NX_BUILD_FAILED"):
            group.AllowDeleteMembers = False
            tx.session.UpdateManager.AddToDeleteList([group])
    tree.update(tx)
    left = {int(f.Tag) for f in tx.part.Features}
    readback.expect(own not in left, "group", "The group is still there")
    readback.expect(
        set(before) <= left and bodies <= common.body_tags(tx),
        "members",
        "Dissolving the group deleted features or bodies",
    )
