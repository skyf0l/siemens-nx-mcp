"""kit.display: another model view in the window and back (``show_view``, ``keeping_view``)."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.kit import display
from tests.kit.fake import FakeTx
from tests.unit.display.fakes import ModelView, display_nx, model_views


class LightweightSectionView(ModelView):
    pass


@pytest.fixture
def nx():
    nx = display_nx()
    model_views(nx)
    return nx


def test_show_view_replaces_the_work_view_once(nx):
    views, layout = nx.part.ModelingViews, nx.part.Layouts.Current
    display.show_view(nx.part, views[1])
    assert views.WorkView is views[1]
    layout.ReplaceView = None  # not called for the view already shown
    display.show_view(nx.part, views[1])


def test_show_view_falls_back_to_make_work_and_checks_the_window(nx):
    views = nx.part.ModelingViews
    nx.part.Layouts = NS(Current=NS(ReplaceView=lambda old, new, fit: None))
    views[1].MakeWork = lambda: setattr(views, "WorkView", views[1])
    display.show_view(nx.part, views[1])
    assert views.WorkView is views[1]
    views[0].MakeWork = lambda: None
    with pytest.raises(NXError) as error:
        display.show_view(nx.part, views[0])
    assert error.value.details["check"] == "shown_view"


def test_keeping_view_brings_the_view_back_with_its_unsaved_camera(nx):
    views = nx.part.ModelingViews
    before = views.WorkView
    before.Scale = 4.0
    with display.keeping_view(FakeTx(nx), nx.part):
        assert views.WorkView is before
        display.show_view(nx.part, views[1])
        assert before.Scale == 1.5  # NX drops the edits with the view
    assert views.WorkView is before and before.Scale == 4.0


def test_keeping_view_leaves_a_section_view_for_the_block(nx):
    views = nx.part.ModelingViews
    own = LightweightSectionView("Section #1", nx.part)
    views.append(own)
    display.show_view(nx.part, own)
    with display.keeping_view(FakeTx(nx), nx.part):
        assert not display.is_section_view(views.WorkView)
    assert views.WorkView is own
    views[:] = [own]
    with pytest.raises(NXError), display.keeping_view(FakeTx(nx), nx.part):
        pass


def test_keeping_view_brings_the_view_back_when_the_block_fails(nx):
    views = nx.part.ModelingViews
    own = LightweightSectionView("Section #1", nx.part)
    views.append(own)
    display.show_view(nx.part, own)
    own.Scale = 7.0
    with pytest.raises(ValueError, match="refused"), display.keeping_view(FakeTx(nx), nx.part):
        assert views.WorkView is not own
        raise ValueError("refused")
    assert views.WorkView is own and own.Scale == 7.0
