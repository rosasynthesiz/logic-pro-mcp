import sys
from types import SimpleNamespace

import pytest

from logic_mcp import snapshot


def _control(desc, role=None, y=20, **attrs):
    return {"AXDescription": desc, "AXRole": role, "rect": (0, y, 10, 10), **attrs}


def _strip(name, x, children):
    label = _control("name", "AXTextField", AXValue=name)
    return {"label": label, "rect": (x, 0, 45, 400), "AXChildren": None if children is None else [label, *children]}


@pytest.fixture
def fake_mixer(monkeypatch):
    win = {"rect": (0, 0, 500, 400), "AXTitle": "Test Project - Tracks"}
    mixers = {}
    active_view = "Single"

    def view(_, want=None):
        nonlocal active_view
        before = active_view
        if want:
            active_view = want
        return before

    def attr(el, name, _):
        value = el.get(name)
        return (-25200, None) if name == "AXChildren" and value is None else (0, value)

    monkeypatch.setattr(snapshot, "_view", view)
    monkeypatch.setattr(snapshot, "_strip_area", lambda _: {"AXChildren": mixers[active_view]})
    monkeypatch.setattr(snapshot.L, "raise_app", lambda *_, **__: True)
    monkeypatch.setattr(snapshot.L, "owns_point", lambda *_: True)
    monkeypatch.setattr(snapshot.time, "sleep", lambda _: None)
    monkeypatch.setattr(snapshot.ax.AS, "AXUIElementCopyAttributeValue", attr)
    monkeypatch.setattr(snapshot.ax, "find", lambda el, **_: el["label"])
    monkeypatch.setattr(snapshot.screen, "element_rect", lambda el: el.get("rect"))
    monkeypatch.setitem(sys.modules, "Quartz", SimpleNamespace(
        CGPoint=lambda x, y: SimpleNamespace(x=x, y=y), CGEventCreate=lambda *_: None,
        CGEventGetLocation=lambda *_: None, CGWarpMouseCursorPosition=lambda *_: None,
        CGEventCreateScrollWheelEvent=lambda *_: None, CGEventSetLocation=lambda *_: None,
        CGEventPost=lambda *_: None, kCGHIDEventTap=0, kCGScrollEventUnitPixel=0,
    ))
    return win, mixers


@pytest.mark.parametrize("case", ["failed_group", "empty_group", "failed_strip", "empty_strip",
                                  "failed_all", "empty_all", "failed_tracks", "empty_tracks", "failed_all_only"])
def test_snapshot_mixer_child_reads_report_unknown_data_and_keep_readable_controls(monkeypatch, fake_mixer, case):
    win, mixers = fake_mixer
    children = None if case == "failed_group" else []
    plugin = _control("Opaque plug-in", "AXGroup", 140, AXChildren=children)
    delay = _control("Delay", "AXGroup", 160, AXChildren=[_control("bypass", AXValue=False)])
    knob = _control("send knob", y=302, AXValueDescription="-12 dB")
    bus = _control("B 1", "AXGroup", 300, AXChildren=[_control("bypass", AXValue=False)])
    controls = None if case == "failed_strip" else [] if case == "empty_strip" else [
        _control("input", y=120), plugin, delay, bus, knob]
    vocal = _strip("Vocal", 100, controls)
    if case == "empty_strip":
        vocal["AXChildren"] = []
    mixers["Tracks"] = None if case == "failed_tracks" else [] if case == "empty_tracks" else [vocal]
    mixers["All"] = None if case == "failed_all" else [] if case == "empty_all" else [vocal]
    if case == "failed_all_only":
        mixers["All"].append(_strip("Aux", 150, None))
    monkeypatch.setattr(snapshot.L, "main_window", lambda _: win)
    monkeypatch.setattr(snapshot.L, "tracks_area", lambda _: object())
    monkeypatch.setattr(snapshot, "headers", lambda _: [{"number": 1, "name": "Vocal", "state": ""}])
    monkeypatch.setattr(snapshot, "read_regions", lambda *_: ({1: []}, [], []))
    monkeypatch.setattr(snapshot, "project_data_path", lambda _: None)
    monkeypatch.setattr(snapshot, "_open_mixer", lambda *_: (win, False))

    if case == "failed_tracks":
        with pytest.raises(RuntimeError, match="Mixer Tracks strip list"):
            snapshot.take(object(), 123)
        assert snapshot._view(win) == "Single"
        return
    result = snapshot.take(object(), 123)
    assert snapshot._view(win) == "Single"
    strip = result["tracks"][0]["strip"]
    if case == "empty_tracks":
        assert strip is None
        assert any("no mixer strip matched" in warning for warning in result["warnings"])
        assert not any("Mixer Tracks strip list" in warning for warning in result["warnings"])
        return
    assert strip["name"] == "Vocal"
    if case == "failed_group":
        assert strip["unclassified_slots"] == [{"name": "Opaque plug-in", "enabled": None, "screen_y": 140}]
        assert strip["inserts"] == [{"name": "Delay", "enabled": True, "slot": None}]
        assert strip["sends"][0]["slot"] is None
        assert strip["sends"][0]["level_db"] == -12
        assert any("group controls" in warning and "indices are uncertain" in warning for warning in result["warnings"])
    elif case == "failed_strip":
        assert strip["unread"] is True
        assert "inserts" not in strip
        assert any("strip controls" in warning for warning in result["warnings"])
    elif case == "empty_strip":
        assert strip["inserts"] == []
        assert "mixer_warnings" not in strip
    else:
        assert "unclassified_slots" not in strip
        assert strip["inserts"] == [{"name": "Delay", "enabled": True, "slot": 1}]
        assert strip["sends"][0]["slot"] == 1
        expected = "Mixer All strip list" if case == "failed_all" else "could not be matched across views"
        assert any(expected in warning for warning in result["warnings"]) is (case in ("failed_all", "empty_all"))

    from logic_mcp import server

    monkeypatch.setattr(server, "_snapshot", result)
    cached = server.logic_snapshot.__wrapped__(action="tracks")["tracks"][0]
    if case == "failed_strip":
        assert cached["inserts"] is None
        assert cached["sends"] is None
        assert cached["mixer_warnings"] == strip["mixer_warnings"]
    if case == "empty_strip":
        assert cached["inserts"] == cached["sends"] == 0
        assert cached["mixer_warnings"] == []
    if case == "failed_group":
        assert cached["inserts"] == cached["sends"] == 1
        assert cached["mixer_warnings"] == [*strip["mixer_warnings"],
                                           "Insert and send counts include confirmed slots only."]
    if case in ("failed_strip", "failed_group"):
        track = server.logic_snapshot.__wrapped__(action="track", track=1)["track"]
        assert track["strip"]["mixer_warnings"] == strip["mixer_warnings"]
    if case == "failed_all":
        others = server.logic_snapshot.__wrapped__(action="other_strips")
        assert others["complete"] is False
        assert any("Mixer All strip list" in warning for warning in others["warnings"])
    if case == "failed_all_only":
        others = server.logic_snapshot.__wrapped__(action="other_strips")
        assert others["complete"] is False
        assert len(others["strips"]) == 1
        aux = others["strips"][0]
        assert aux["name"] == "Aux"
        assert aux["unread"] is True
        assert "inserts" not in aux
        assert any("strip controls" in warning for warning in aux["mixer_warnings"])


@pytest.mark.parametrize("reference", ["failed", "empty", "recovered"])
def test_unreadable_reference_does_not_turn_a_plugin_into_a_confirmed_insert(fake_mixer, reference):
    win, mixers = fake_mixer
    plugin = _control("Instrument", "AXGroup", 120, AXChildren=[_control("bypass", AXValue=False)])
    selected = _strip("Requested", 100, [plugin])
    if reference == "empty":
        unrequested = _strip("Reference", 150, [])
    else:
        unrequested = _strip("Reference", 150, None)
    mixers["All"] = [selected, unrequested]
    if reference == "recovered":
        mixers["All"].append(_strip("Second reference", 200, [_control("input", y=120)]))

    strips, complete = snapshot.read_mixer(None, 123, win, "All", only=lambda names: {names.index("Requested")})

    assert complete
    selected = strips[0]
    assert selected["inserts"] == []
    if reference == "recovered":
        assert selected["instrument"] == {"name": "Instrument", "enabled": True}
        assert "mixer_warnings" not in selected
    else:
        assert selected["unclassified_slots"] == [{"name": "Instrument", "enabled": True}]
        assert selected["slot_classification_complete"] is False
        assert any("reference strip" in warning for warning in selected.get("mixer_warnings", [])) is (reference == "failed")
