"""Logic Pro 13 Accessibility quirks, replayed with a fake tree (no Logic, no AX grant needed)."""
from __future__ import annotations

import pytest

pytest.importorskip("ApplicationServices")

from logic_mcp.channels import ax, ax_logic, screen  # noqa: E402


def test_one_bad_child_does_not_hide_the_others(monkeypatch):
    kids = ["a", None, "c"]
    monkeypatch.setattr(ax.AS, "AXUIElementCopyAttributeValue", lambda *a: (-25200, None))
    monkeypatch.setattr(ax.AS, "AXUIElementGetAttributeValueCount", lambda *a: (0, len(kids)))
    monkeypatch.setattr(ax.AS, "AXUIElementCopyAttributeValues",
                        lambda el, name, i, n, _: (0, [kids[i]]) if kids[i] else (-25200, None))
    assert ax.children("parent") == ["a", "c"]


def test_other_errors_still_mean_no_children(monkeypatch):
    monkeypatch.setattr(ax.AS, "AXUIElementCopyAttributeValue", lambda *a: (-25205, None))
    assert ax.children("leaf") == []


def test_regions_are_filed_under_the_header_at_the_same_height(monkeypatch):
    def node(role, desc, y=None, kids=()):
        return {"role": role, "desc": desc, "y": y, "kids": list(kids)}

    header = node("AXGroup", "Tracks header", kids=[
        node("AXLayoutItem", "Track 1 “Vocal”", 100), node("AXLayoutItem", "Track 2 “Bass”", 120)])
    # Both lane descriptions are wrong, as Logic 13 publishes them; their heights are right.
    area = node("AXGroup", "Tracks contents", kids=[
        node("AXLayoutArea", "Track 2 “Bass”", 100, [node("AXLayoutItem", "verse", 100)]),
        node("AXLayoutArea", "Track 3 “Keys”", 120, [node("AXLayoutItem", "riff", 120)]),
        node("AXLayoutArea", "Track 4 “Pad”", 140, [node("AXLayoutItem", "stray", 140)]),
        node("AXLayoutArea", "Track 5 “Drums”", None, [node("AXLayoutItem", "intro")]),
        node("AXLayoutArea", "Track 6 “Piano”", 180, [node("AXLayoutItem", "outro")])])
    monkeypatch.setattr(ax, "children", lambda el: el["kids"])
    monkeypatch.setattr(ax, "role", lambda el: el["role"])
    monkeypatch.setattr(ax, "desc", lambda el: el["desc"])
    monkeypatch.setattr(ax, "title", lambda el: None)
    monkeypatch.setattr(ax, "attr", lambda el, name: None)
    monkeypatch.setattr(screen, "element_rect",
                        lambda el: (0.0, float(el["y"]), 10.0, 20.0) if el["y"] is not None else None)
    monkeypatch.setattr(ax_logic, "tracks_header", lambda win: header)
    monkeypatch.setattr(ax_logic, "tracks_area", lambda win: area)

    regions = ax_logic.list_regions("win")
    assert [(r["track"], r["track_name"], r["name"], r["visible"]) for r in regions] == [
        (1, "Vocal", "verse", True), (2, "Bass", "riff", True),
        (5, "Drums", "intro", False), (6, "Piano", "outro", False)]
    assert regions[2]["screen"] is None
    assert regions[3]["screen"] is None
    assert ax_logic.list_regions("win", track=5) == [regions[2]]
