"""Named model views on the shared fake kernel, with fake views, layout and UF ``View``."""

import copy
from types import SimpleNamespace as NS

import pytest

from tests.kit import NXException, run
from tests.kit.objects import point
from tests.unit.display.fakes import ModelView, display_nx, model_views


@pytest.fixture
def nx():
    nx = display_nx()
    part = nx.part
    views = model_views(nx)
    nx.work_view = views.WorkView
    nx.view_error = None
    nx.follow_copy = True  # NX may put the saved copy in the window

    def save_as(view, name, copy_edits, move_dependencies):
        assert (copy_edits, move_dependencies) == (True, False)
        if nx.view_error:
            raise nx.view_error
        made = ModelView(name, part)
        made.Matrix, made.Origin, made.Scale = view.Matrix, copy.copy(view.Origin), view.Scale
        made.saved = (made.Matrix, made.Origin, made.Scale)
        views.append(made)
        if nx.follow_copy:
            views.WorkView = made
        return made

    part.Views.SaveAsPreservingCase = save_as
    by_tag = lambda tag: next(v for v in views if v.Tag == tag)  # noqa: E731
    nx.uf.View = NS(
        Rename=lambda tag, name: by_tag(tag).SetName(name.upper()),
        Delete=lambda tag: views.remove(by_tag(tag)),
    )
    return nx


def _ref(nx, name):
    rows = run(nx, "nx_list_model_views").data["views"]
    return next(r["view"]["id"] for r in rows if r["view"]["name"].casefold() == name.casefold())


def test_list_marks_the_standard_and_the_shown_view(nx):
    out = run(nx, "nx_list_model_views")
    assert out.ok, out.error
    assert out.data["count"] == 2
    first, top = out.data["views"]
    assert first["shown"] is True and first["standard"] is True and first["scale"] == 1.5
    assert top["looks_from"] == "top" and top["shown"] is False
    assert top["view_from"] == [0.0, 0.0, 1.0] and top["up"] == [0.0, 1.0, 0.0]


@pytest.mark.parametrize("follow", [True, False])
def test_save_keeps_the_window_and_stores_its_camera(nx, follow):
    nx.follow_copy = follow
    work = nx.part.ModelingViews.WorkView
    work.Scale, work.Origin = 3.25, point(4, 5, 6)
    out = run(nx, "nx_edit_model_view", action="save", name="Port side")
    assert out.ok, out.error
    assert out.data["view"]["view"]["name"] == "Port side" and out.data["view"]["scale"] == 3.25
    assert out.data["view"]["shown"] is False and out.data["view"]["standard"] is False
    assert out.data["shown"] == "Trimetric" and nx.part.ModelingViews.WorkView is work
    assert work.Scale == 3.25


def test_show_brings_a_view_back_at_its_scale(nx):
    run(nx, "nx_edit_model_view", action="save", name="A")
    nx.part.ModelingViews.WorkView.Scale = 9.0
    out = run(nx, "nx_edit_model_view", action="show", view=_ref(nx, "A"))
    assert out.ok, out.error
    assert out.data["shown"] == "A" and out.data["previous"] == "Trimetric"
    assert out.data["view"]["scale"] == 1.5 and out.data["view"]["shown"] is True


def test_rename_and_delete_a_saved_view(nx):
    run(nx, "nx_edit_model_view", action="save", name="A")
    renamed = run(nx, "nx_edit_model_view", action="rename", view=_ref(nx, "A"), name="Bow")
    assert renamed.ok, renamed.error
    assert renamed.data["view"]["view"]["name"] == "BOW" and renamed.data["previous"] == "A"
    gone = run(nx, "nx_edit_model_view", action="delete", view=_ref(nx, "Bow"))
    assert gone.ok and gone.data["deleted"] == "BOW" and gone.data["view"] is None
    assert [v.Name for v in nx.part.ModelingViews] == ["Trimetric", "Top"]


def test_refusals_change_nothing(nx):
    run(nx, "nx_edit_model_view", action="save", name="A")
    top, a = _ref(nx, "Top"), _ref(nx, "A")
    cases = [
        ({"action": "save", "name": "a"}, "NX_NAME_CONFLICT"),
        ({"action": "save", "name": "Front"}, "NX_NAME_CONFLICT"),
        ({"action": "save", "name": "B", "view": top}, "NX_INVALID_ARGUMENT"),
        ({"action": "save"}, "NX_INVALID_ARGUMENT"),
        ({"action": "show", "view": a, "name": "B"}, "NX_INVALID_ARGUMENT"),
        ({"action": "rename", "view": top, "name": "B"}, "NX_READ_ONLY"),
        ({"action": "rename", "view": a, "name": "a"}, "NX_NAME_CONFLICT"),
        ({"action": "delete", "view": top}, "NX_READ_ONLY"),
    ]
    for args, code in cases:
        out = run(nx, "nx_edit_model_view", **args)
        assert (out.error["code"], out.mutation_outcome) == (code, "not_started"), args
    run(nx, "nx_edit_model_view", action="show", view=a)
    shown = run(nx, "nx_edit_model_view", action="delete", view=a)
    assert shown.error["code"] == "NX_IN_USE" and shown.mutation_outcome == "not_started"


def test_save_rolls_back_on_a_native_error_and_on_another_camera(nx):
    nx.view_error = NXException(3, "no")
    failed = run(nx, "nx_edit_model_view", action="save", name="A")
    assert failed.error["code"] == "NX_BUILD_FAILED" and failed.mutation_outcome == "rolled_back"
    nx.view_error = None
    save = nx.part.Views.SaveAsPreservingCase

    def wrong(*args):
        made = save(*args)
        made.Scale = 77.0
        made.saved = (made.Matrix, made.Origin, made.Scale)
        return made

    nx.part.Views.SaveAsPreservingCase = wrong
    other = run(nx, "nx_edit_model_view", action="save", name="B")
    assert not other.ok and other.mutation_outcome == "rolled_back"


def test_compensating_undo_of_save_show_and_rename(nx):
    views = nx.part.ModelingViews
    run(nx, "nx_edit_model_view", action="save", name="A")
    undone = run(nx, "nx_undo_operation", mode="compensate")
    assert undone.ok, undone.error
    assert [v.Name for v in views] == ["Trimetric", "Top"]
    run(nx, "nx_edit_model_view", action="show", view=_ref(nx, "Top"))
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    assert views.WorkView.Name == "Trimetric"
    run(nx, "nx_edit_model_view", action="save", name="A")
    run(nx, "nx_edit_model_view", action="rename", view=_ref(nx, "A"), name="B")
    assert run(nx, "nx_undo_operation", mode="compensate").ok
    assert views[-1].Name == "A"


def test_undo_of_show_brings_the_unsaved_camera_back(nx):
    """NX drops the camera edits of the view it takes out of the window (seen on 2406)."""
    views = nx.part.ModelingViews
    trimetric = views[0]
    assert run(nx, "nx_set_camera", orientation="front").ok
    trimetric.Scale = 4.0
    assert run(nx, "nx_edit_model_view", action="show", view=_ref(nx, "Top")).ok
    assert trimetric.Scale == 1.5
    undone = run(nx, "nx_undo_operation", mode="compensate")
    assert undone.ok, undone.error
    assert views.WorkView is trimetric and trimetric.Scale == 4.0
    assert run(nx, "nx_get_camera").data["view"] == "front"
