"""Promoted bodies (NX: Insert, Associative Copy, Promote Body): a component's body taken
into the assembly, where assembly-level features can cut it while the component's own part
stays as it is (match drilling, machining after welding).

NX 2406 findings encoded here:

- ``Features.CreatePromotionBuilder(None)`` takes occurrence bodies (``Body``, a selection
  list) in the work part. One feature per body here, so each promoted body has its own
  source. The feature always follows the component's part: ``Associative`` false (and
  ``ConvertToLinkedBody`` true) is ignored, it reads back true and an edit of the part
  changes the promoted body.
- The promoted body takes the place of its source: the component's ``FindOccurrence``
  then finds none, while its other bodies stay. A second promotion of the body fails with
  1750002, "The Selected Body Is Already Promoted In The Work Part."
- The source occurrence stays alive with the promoted body as its ``Prototype``, so the
  component's ``FindOccurrence(promoted body)`` tells what was promoted from it.
  ``CreatePromotionBuilder(feature).Body`` can come back empty.
- The promoted body lies on its source, so it is checked by volume and by its box in
  assembly coordinates.
"""

from __future__ import annotations

from typing import Annotated, NoReturn, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, RefTo
from nx_mcp.domains.assembly import component_state as state
from nx_mcp.domains.assembly import wave
from nx_mcp.kit import args, builders, display, geom, measure, readback, result, select
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import features as kfeatures
from nx_mcp.kit.bodies import is_body

ALREADY_PROMOTED = 1750002  # NX: "The Selected Body Is Already Promoted In The Work Part."
PromotedRef = Annotated[str, RefTo("body", "component")]


class PromotedBody(TypedDict):
    source: result.Row
    component: result.Row
    feature: result.Row
    body: result.Row
    volume: float


class PromotionData(TypedDict):
    promoted: list[PromotedBody]


def _promotions(part) -> list:
    return [
        f for f in kfeatures.timeline(part) if str(f.FeatureType).upper().startswith("PROMOTION")
    ]


def _promoted(tx, ref, field, features) -> NoReturn:
    fail(
        "NX_ALREADY_EXISTS",
        f"{ref} shows no solid body: a promotion already took it into the assembly",
        field=field,
        hint="NX promotes a body once: work on the promoted body (details.bodies), or delete "
        "its promotion and promote again",
        details={
            "features": [tx.ref(f, "feature") for f in features[:10]],
            "bodies": [tx.ref(b, "body") for f in features[:10] for b in f.GetBodies()],
        },
    )


def _taken_from(tx, component) -> list:
    """The promotions of ``component``'s bodies: it shows the promoted body in their place."""
    return [
        f
        for f in _promotions(tx.part)
        if any(component.FindOccurrence(b) is not None for b in f.GetBodies())
    ]


def _sources(tx, refs) -> list:
    """``[(occurrence body, component)]`` of the bodies and components given."""
    out: list = []
    for i, ref in enumerate(refs):
        field = f"/bodies/{i}"
        obj = select.resolve(tx, ref, "body", "component", field=field)
        if tx.kind_of(obj) == "component":
            c = state.nested(tx, ref, field)
            if c.IsSuppressed or c.Prototype is None:
                fail("NX_INVALID_ARGUMENT", f"{ref} is suppressed or not loaded", field=field)
            if not any(getattr(b, "IsSolidBody", False) for b in kbodies.occurrences(c)):
                taken = _taken_from(tx, c)
                if taken:
                    _promoted(tx, ref, field, taken)
            found = wave._component_bodies(ref, c, field)
        elif not getattr(obj, "IsOccurrence", False):
            fail("NX_WRONG_OWNER", f"{ref} is a part's own body, not one a component shows",
                 field=field, hint="Pass the component, or its occurrence body: "
                 "nx_find_geometry(owner=<component ref>, kind='body')")  # fmt: skip
        else:
            select.in_tree(tx, obj, field, ref=ref)
            taken = [
                f
                for f in _promotions(tx.part)
                if any(display.same(b, obj.Prototype) for b in f.GetBodies())
            ]
            if taken:
                _promoted(tx, ref, field, taken)
            found = [(obj, obj.OwningComponent)]
        for occurrence, owner in found:
            if any(display.same(occurrence, o) for o, _c in out):
                fail("NX_INVALID_ARGUMENT", f"{ref} is listed twice", field=field)
            out.append((occurrence, owner))
    return out


@tool(
    effect="model",
    label="Promote component body",
    summary="Promote {bodies}",
    keywords=(
        "promote body",
        "promotion",
        "assembly level feature",
        "match drilling",
        "machine after assembly",
        "weld preparation",
    ),
    requires=("work_part", "no_active_sketch", "assembly"),
    cost="light",
    invalidates="deleted",
    example={"bodies": ["o:4"]},
)
def nx_create_promotion(
    tx: Tx,
    *,
    bodies: Annotated[
        list[PromotedRef],
        Items(1, 50),
        Doc("Occurrence bodies, or components (every solid body they show)"),
    ],
) -> PromotionData:
    """Promote component bodies into the work assembly, to cut or drill them there only.
    Each makes a feature with a body of the assembly at the component's place; the
    component's part keeps its shape and its later edits reach the promoted body, which the
    component itself shows no more. NX promotes a body once. To cut components without a
    copy use nx_create_assembly_cut."""
    args.distinct("/bodies", bodies, "bodies")
    with tx.checks():
        sources = _sources(tx, bodies)
    part = tx.part
    out: list[PromotedBody] = []
    for i, (source, owner) in enumerate(sources):
        tx.checkpoint(i, len(sources))
        row = wave._source_rows(tx, "body", [source], [owner])[0]  # NX renames it after
        want = measure.volume(tx, source)
        low, high = measure.bounds(tx, source)
        with builders.build(
            tx,
            part.Features.CreatePromotionBuilder,
            None,
            codes={ALREADY_PROMOTED: "NX_ALREADY_EXISTS"},
        ) as b:
            b.ConvertToLinkedBody = False
            b.Body.Add(source)
            features, outputs = wave._outputs(b, b.commit())
        made = [o for o in outputs if is_body(o) and not getattr(o, "IsOccurrence", False)]
        readback.expect(len(features) == 1 and len(made) == 1, f"promoted[{i}]",
                        "NX did not promote exactly one body", actual=len(made))  # fmt: skip
        body = made[0]
        readback.expect(display.same(body.OwningPart, part), f"owner[{i}]",
                        "The promoted body is not in the assembly")  # fmt: skip
        volume = wave._same_value(measure.volume(tx, body), want, f"volume[{i}]", "volume")
        got = measure.bounds(tx, body)
        limit = 1e-3 * max(1.0, geom.dist(low, high))
        for name, a, w in zip(("low", "high"), got, (low, high), strict=True):
            readback.expect_close(a, w, f"box[{i}].{name}", limit)
        out.append(
            {
                "source": row,
                "component": tx.ref(owner, "component"),
                "feature": tx.ref(features[0], "feature"),
                "body": tx.ref(body, "body"),
                "volume": volume,
            }
        )
    tx.warn(
        "NX_NOTE",
        "The components no longer show the promoted bodies: the assembly's own "
        "bodies stand in for them, use data.promoted[].body from now on",
    )
    return {"promoted": out}
