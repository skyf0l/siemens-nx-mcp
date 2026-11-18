"""A long rotating component must fit at intermediate frames, not only the ends."""

import pytest

from nx_mcp.domains.assembly import animation
from nx_mcp.kit import pose


def test_half_turn_includes_the_midpoint_arc_in_camera_bounds(monkeypatch):
    monkeypatch.setattr(animation, "_solids", lambda component: [component])
    monkeypatch.setattr(animation.measure, "bounds", lambda tx, solids: ([0, -1, -1], [100, 1, 1]))
    monkeypatch.setattr(animation.structure, "pose", lambda component: ([0, 0, 0], pose.identity()))
    monkeypatch.setattr(
        animation.exploded,
        "exploded_pose",
        lambda child: ([0, 0, 0], pose.axis_rotation([0, 0, 1], 180)),
    )
    entries = [(object(), object(), None, False)]
    endpoints = animation._motion_points(None, entries, 2)
    all_frames = animation._motion_points(None, entries, 3)
    assert max(p[1] for p in endpoints) == pytest.approx(1)
    assert max(p[1] for p in all_frames) == pytest.approx(100)
