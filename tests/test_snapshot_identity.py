import sys
from types import SimpleNamespace

import pytest

from logic_mcp import snapshot


@pytest.mark.parametrize("scenario", [
    "wrong_document", "duplicate_without_identity", "pick_matching_document", "single_without_identity",
    "both_missing_single", "mixer_identifies_other", "open_single", "open_wrong_document", "open_ambiguous",
    "open_wrong_focus",
])
def test_take_verifies_mixer_ownership_before_touching_it(monkeypatch, scenario):
    root = object()
    arrangement = {"title": "Mix One - Tracks", "AXDocument": "file:///first/Mix%20One.logicx"}
    duplicate = {"title": "Mix One - Tracks", "AXDocument": "file:///second/Mix%20One.logicx"}
    matching_mixer = {"title": "Mix One - Mixer", "AXDocument": "file://localhost/first/Mix%20One.logicx/"}
    other_mixer = {"title": "Mix One - Mixer", "AXDocument": "file:///second/Mix%20One.logicx"}
    focus = arrangement
    windows = [arrangement]
    if scenario == "wrong_document":
        windows.extend([duplicate, other_mixer])
    elif scenario == "duplicate_without_identity":
        windows.extend([duplicate, {"title": matching_mixer["title"]}])
    elif scenario == "pick_matching_document":
        windows.extend([duplicate, other_mixer, matching_mixer])
    elif scenario == "single_without_identity":
        matching_mixer.pop("AXDocument")
        windows.append(matching_mixer)
    elif scenario == "both_missing_single":
        arrangement.pop("AXDocument")
        matching_mixer.pop("AXDocument")
        windows.append(matching_mixer)
    elif scenario == "mixer_identifies_other":
        arrangement.pop("AXDocument")
        windows.extend([{**duplicate, "title": "Other - Tracks"}, other_mixer])
    elif scenario == "open_ambiguous":
        windows.append(duplicate)
    elif scenario == "open_wrong_focus":
        focus = {"title": "Other - Tracks", "AXDocument": "file:///second/Other.logicx"}
        windows.append(focus)

    resized, opened, reads = [], [], []

    def open_menu(*_):
        opened.append(True)
        windows.append(other_mixer if scenario == "open_wrong_document" else matching_mixer)

    def read_mixer(_, pid, mixer, view, only=None):
        reads.append(mixer)
        return [{"name": "Vocal", "volume_db": -12 if mixer is matching_mixer else -42}], True

    def attr(el, name):
        return focus if el is root and name == "AXMainWindow" else el.get(name)

    monkeypatch.setattr(snapshot.L, "main_window", lambda _: arrangement)
    monkeypatch.setattr(snapshot.L, "tracks_area", lambda _: object())
    monkeypatch.setattr(snapshot, "headers", lambda _: [{"number": 1, "name": "Vocal", "state": ""}])
    monkeypatch.setattr(snapshot, "read_regions", lambda *_: ({1: []}, [], []))
    monkeypatch.setattr(snapshot, "project_data_path", lambda _: None)
    monkeypatch.setattr(snapshot, "_view", lambda *args: "Tracks")
    monkeypatch.setattr(snapshot, "read_mixer", read_mixer)
    monkeypatch.setattr(snapshot.time, "sleep", lambda _: None)
    monkeypatch.setattr(snapshot.ax, "windows", lambda _: windows.copy())
    monkeypatch.setattr(snapshot.ax, "title", lambda el: el["title"])
    monkeypatch.setattr(snapshot.ax, "attr", attr)
    monkeypatch.setattr(snapshot.ax, "press_menu", open_menu)
    monkeypatch.setattr(snapshot.ax, "press", lambda _: True)
    monkeypatch.setitem(sys.modules, "ApplicationServices", SimpleNamespace(
        kAXValueCGPointType=0, kAXValueCGSizeType=1, AXValueCreate=lambda kind, value: value,
        AXUIElementSetAttributeValue=lambda win, attr, value: resized.append(win),
    ))
    monkeypatch.setitem(sys.modules, "Quartz", SimpleNamespace(
        CGMainDisplayID=lambda: 0,
        CGDisplayBounds=lambda _: SimpleNamespace(size=SimpleNamespace(width=1024, height=768)),
        CGPoint=lambda *coords: coords, CGSize=lambda *size: size,
    ))

    if scenario in ("pick_matching_document", "single_without_identity", "both_missing_single", "open_single"):
        result = snapshot.take(root, 123)
        assert result["tracks"][0]["strip"]["volume_db"] == -12
        assert resized == [matching_mixer, matching_mixer]
        assert reads == [matching_mixer, matching_mixer]
        assert len(opened) == (scenario == "open_single")
    else:
        with pytest.raises(RuntimeError, match="Mixer"):
            snapshot.take(root, 123)
        assert resized == []
        assert reads == []
        assert len(opened) == (scenario == "open_wrong_document")
