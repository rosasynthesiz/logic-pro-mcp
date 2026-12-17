import sys
from types import SimpleNamespace

import pytest

from logic_mcp import snapshot


@pytest.mark.parametrize(("desc", "text", "value", "expected"), [
    ("pan", "L23", None, -23), ("pan", " C ", None, 0), ("stereo pan", "r40", None, 40),
    ("pan", "L64", None, -64), ("pan", "R63", None, 63), ("pan", "R64", None, None),
    ("pan", None, 0, 0), ("stereo pan", "unavailable", -29, -29), ("pan", "−3.5", None, -3.5),
    ("pan", "unavailable", "nan", None), ("pan", None, None, None), ("pan", "L23", 41, -23),
])
def test_pan_uses_signed_mixer_units_and_marks_unreadable_controls(monkeypatch, desc, text, value, expected):
    control = {"desc": desc, "AXValueDescription": text, "value": value}
    monkeypatch.setattr(snapshot.ax, "role", lambda el: el.get("role"))
    monkeypatch.setattr(snapshot.ax, "desc", lambda el: el["desc"])
    monkeypatch.setattr(snapshot.ax, "attr",
                        lambda el, key: el.get("kids", []) if key == snapshot.ax.A_CHILDREN else el.get(key))
    monkeypatch.setattr(snapshot.ax, "value", lambda el: el.get("value"))

    strip = snapshot.read_strip({"kids": [control]})

    assert strip["pan"] == expected
    assert strip["pan_kind"] == desc
    assert ("pan" in strip.get("unread_controls", [])) is (expected is None)


def test_take_refuses_to_pair_single_view_strips_after_a_failed_switch(monkeypatch):
    win, mixer = object(), object()
    calls = []

    def view(_, want=None):
        calls.append(want)
        return "Single"

    def strip_area(_):
        calls.append("read strips")
        return None

    monkeypatch.setitem(sys.modules, "Quartz", SimpleNamespace())
    monkeypatch.setattr(snapshot.L, "main_window", lambda _: win)
    monkeypatch.setattr(snapshot.L, "tracks_area", lambda _: object())
    monkeypatch.setattr(snapshot, "headers", lambda _: [{"number": 1, "name": "Vocal", "state": ""}])
    monkeypatch.setattr(snapshot, "read_regions", lambda *_: ({1: []}, [], []))
    monkeypatch.setattr(snapshot, "project_data_path", lambda _: None)
    monkeypatch.setattr(snapshot, "_mixer_window", lambda _: None)
    monkeypatch.setattr(snapshot, "_open_mixer", lambda *_: (mixer, False))
    monkeypatch.setattr(snapshot, "_view", view)
    monkeypatch.setattr(snapshot, "_strip_area", strip_area)

    with pytest.raises(RuntimeError, match="did not confirm the Mixer Tracks view"):
        snapshot.take(object(), 123)
    assert calls == [None, "Tracks", None, "Single"]


@pytest.mark.parametrize(("values", "expected"), [(('1', '0'), "Single"), (('0', '1'), "Tracks"), ((True, True), None)])
def test_mixer_view_requires_one_confirmed_selection(monkeypatch, values, expected):
    monkeypatch.setattr(snapshot.ax, "find_all", lambda *_, **__: ["Single", "Tracks"])
    monkeypatch.setattr(snapshot.ax, "desc", lambda option: option)
    monkeypatch.setattr(snapshot.ax, "value", dict(zip(["Single", "Tracks"], values)).get)

    assert snapshot._view(object()) == expected


@pytest.mark.parametrize(("reference_x", "selective", "reference_row"), [
    (150, False, 120), (150, True, 120), (550, True, 120), (150, False, None), (550, True, None),
])
def test_mixer_read_calibrates_and_keeps_physical_insert_slots(monkeypatch, reference_x, selective, reference_row):
    def plugin(name, y, bypass=False):
        return {"role": "AXGroup", "desc": name, "y": y,
                "kids": [{"desc": "bypass", "value": bypass}]}

    def empty_fx(y):
        return {"role": "AXButton", "desc": "audio effect", "y": y, "AXHelp": "Audio Effect slot"}

    def strip(name, x, kids):
        return {"rect": (x, 0, 45, 400), "kids": [{"desc": "name", "value": name}, *kids]}

    selected = strip("Software Instrument", 100, [
        plugin("Compressor", 160, bypass=True), empty_fx(140), plugin("Instrument", 120),
        empty_fx(180), plugin("MIDI Arp", 100), plugin("Delay", 200), empty_fx(220), empty_fx(140),
        plugin("B 1", 300), {"desc": "send knob", "y": 302, "AXValueDescription": "-12 dB"},
    ])
    reference_controls = [{"desc": "input", "y": reference_row}] if reference_row or selective else []
    reference = strip("Reference", reference_x, reference_controls)
    area = {"kids": [selected, reference]}
    win = {"rect": (0, 0, 500, 400)}
    viewport = 0

    def geometry(el):
        if el is selected or el is reference:
            x, y, width, height = el["rect"]
            return x - viewport, y, width, height
        return el.get("rect") or ((0, el["y"], 10, 10) if el.get("y") is not None else None)

    def scroll(_, delta):
        nonlocal viewport
        viewport = 0 if delta > 0 else 300

    monkeypatch.setattr(snapshot, "_view", lambda *_: "All")
    monkeypatch.setattr(snapshot, "_strip_area", lambda _: area)
    monkeypatch.setattr(snapshot.L, "raise_app", lambda *_, **__: True)
    monkeypatch.setattr(snapshot.L, "owns_point", lambda *_: True)
    monkeypatch.setattr(snapshot.time, "sleep", lambda _: None)
    monkeypatch.setattr(snapshot.ax, "role", lambda el: el.get("role"))
    monkeypatch.setattr(snapshot.ax, "desc", lambda el: el.get("desc"))
    monkeypatch.setattr(snapshot.ax, "attr",
                        lambda el, key: el.get("kids", []) if key == snapshot.ax.A_CHILDREN else el.get(key))
    monkeypatch.setattr(snapshot.ax, "value", lambda el: el.get("value"))
    monkeypatch.setattr(snapshot.ax, "find", lambda el, **_: el["kids"][0])
    monkeypatch.setattr(snapshot.screen, "element_rect", geometry)
    monkeypatch.setitem(sys.modules, "Quartz", SimpleNamespace(
        CGPoint=lambda x, y: SimpleNamespace(x=x, y=y),
        CGEventCreate=lambda *_: None,
        CGEventGetLocation=lambda *_: None,
        CGWarpMouseCursorPosition=lambda *_: None,
        CGEventCreateScrollWheelEvent=lambda *args: args[-1],
        CGEventSetLocation=lambda *_: None,
        CGEventPost=scroll,
        kCGHIDEventTap=0,
        kCGScrollEventUnitPixel=0,
    ))

    def only(names):
        return [names.index("Software Instrument")]

    wanted, complete = snapshot.read_mixer(None, 123, win, "All", only=only if selective else None)
    assert complete
    assert wanted[1]["name"] == "Reference"
    assert wanted[1].get("unread", False) is selective
    assert wanted[0]["sends"] == [{"slot": 1, "bus": "Bus 1", "level_text": "-12 dB",
                                   "level_db": -12.0, "enabled": True}]
    if reference_row is None:
        assert wanted[0]["instrument"] is None
        assert wanted[0]["midi_fx"] == []
        assert wanted[0]["inserts"] == []
        assert wanted[0]["slot_classification_complete"] is False
        assert [slot["name"] for slot in wanted[0]["unclassified_slots"]] == [
            "MIDI Arp", "Instrument", "Compressor", "Delay"]
        assert "slot_classification_complete" not in wanted[1]
        return
    assert wanted[0]["instrument"] == {"name": "Instrument", "enabled": True}
    assert wanted[0]["midi_fx"] == [{"name": "MIDI Arp", "enabled": True}]
    assert wanted[0]["inserts"] == [
        {"slot": 2, "name": "Compressor", "enabled": False},
        {"slot": 4, "name": "Delay", "enabled": True},
    ]
    assert "slot_classification_complete" not in wanted[0]


@pytest.mark.parametrize(("empty_y", "slot"), [(140, 2), (180, 1), (None, None)])
def test_insert_indices_require_readable_empty_effect_rows(monkeypatch, empty_y, slot):
    fx = {"desc": "Compressor", "y": 160, "role": "AXGroup", "kids": [{"desc": "bypass", "value": False}]}
    empty = {"desc": "Audio FX", "role": "AXButton", "AXHelp": "Audio Effect slot", "y": empty_y}
    strip = {"kids": [{"desc": "name", "value": "Vocal"}, {"desc": "input", "y": 120}, empty, fx]}
    area = {"kids": [strip]}
    win = object()
    monkeypatch.setattr(snapshot, "_view", lambda *args: "Tracks")
    monkeypatch.setattr(snapshot, "_strip_area", lambda _: area)
    monkeypatch.setattr(snapshot.L, "raise_app", lambda *_, **__: True)
    monkeypatch.setattr(snapshot.L, "owns_point", lambda *_: True)
    monkeypatch.setattr(snapshot.time, "sleep", lambda _: None)
    monkeypatch.setattr(snapshot.ax, "role", lambda el: el.get("role"))
    monkeypatch.setattr(snapshot.ax, "desc", lambda el: el.get("desc"))
    monkeypatch.setattr(snapshot.ax, "attr",
                        lambda el, key: el.get("kids", []) if key == snapshot.ax.A_CHILDREN else el.get(key))
    monkeypatch.setattr(snapshot.ax, "value", lambda el: el.get("value"))
    monkeypatch.setattr(snapshot.ax, "find", lambda el, **_: el["kids"][0])

    def geometry(el):
        if el is win:
            return (0, 0, 500, 400)
        if el is strip:
            return (100, 0, 45, 400)
        return (0, el["y"], 10, 10) if el.get("y") is not None else None

    monkeypatch.setattr(snapshot.screen, "element_rect", geometry)
    monkeypatch.setitem(sys.modules, "Quartz", SimpleNamespace(
        CGPoint=lambda x, y: SimpleNamespace(x=x, y=y), CGEventCreate=lambda *_: None,
        CGEventGetLocation=lambda *_: None, CGWarpMouseCursorPosition=lambda *_: None,
        CGEventCreateScrollWheelEvent=lambda *_: None, CGEventSetLocation=lambda *_: None,
        CGEventPost=lambda *_: None, kCGHIDEventTap=0, kCGScrollEventUnitPixel=0,
    ))
    strips, complete = snapshot.read_mixer(None, 123, win, "Tracks")
    assert complete
    assert strips[0]["inserts"] == [{"slot": slot, "name": "Compressor", "enabled": True}]
    assert strips[0].get("insert_slots_complete", True) is (empty_y is not None)


@pytest.mark.parametrize("scenario", ["no_hidden", "hidden", "replaced_hidden", "ambiguous", "unavailable",
                                      "unknown_original_view"])
def test_snapshot_collects_all_only_strips_or_reports_partial_coverage(monkeypatch, tmp_path, scenario):
    track_strips = [{"name": "Vocal", "slot_classification_complete": False},
                    {"name": "Shared", "sends_complete": False}, {"name": "Stereo Out"}]
    all_strips = [*track_strips, {"name": "All-only bus", "output": "Bus 9", "unread_controls": ["bypass"],
                                 "slot_classification_complete": False, "insert_slots_complete": False}]
    heads = [{"number": 1, "name": "Vocal", "state": ""}, {"number": 2, "name": "Stereo Out", "state": ""}]
    path = tmp_path / "ProjectData"
    has_hidden_track = scenario in ("hidden", "replaced_hidden")
    if has_hidden_track:
        heads[0]["item"] = {"AXDisclosing": False}
        heads[1]["number"] = 3
        hidden_strip = ({"name": "Hidden Keys", "instrument": {"name": "Piano"}} if scenario == "hidden"
                        else {"name": "Live Reverb Aux", "volume_db": -13, "inserts": [{"name": "Space Designer"}]})
        all_strips.insert(1, hidden_strip)
        path.touch()
        (tmp_path / "MetaData.plist").write_bytes(b'<plist version="1.0"><dict/></plist>')
        monkeypatch.setattr(snapshot, "read_file", lambda *_: {
            "tracks": [
                {"number": 1, "name": "Vocal", "object_id": 10, "depth": 0, "parent": None, "regions": []},
                {"number": 2, "name": "Hidden Keys", "object_id": 11, "depth": 1, "parent": 1, "regions": []},
                {"number": 3, "name": "Stereo Out", "object_id": 12, "depth": 0, "parent": None, "regions": []},
            ],
            "mixer_order": [(10, "Vocal"), (11, "Hidden Keys"), (13, "Shared"), (12, "Stereo Out"), (14, "All-only bus")],
        })
    if scenario == "ambiguous":
        all_strips.insert(2, {"name": "Shared"})

    calls = []

    def read_mixer(_, pid, win, view, only=None):
        calls.append(view)
        if view == "Tracks":
            return track_strips, True
        if scenario == "unavailable":
            raise RuntimeError("unexpectedly no All view")
        wanted = set(range(len(all_strips)) if only is None else only([s["name"] for s in all_strips]))
        return [s if j in wanted else {"name": s["name"], "unread": True} for j, s in enumerate(all_strips)], True

    monkeypatch.setattr(snapshot.L, "main_window", lambda _: object())
    monkeypatch.setattr(snapshot.L, "tracks_area", lambda _: object())
    monkeypatch.setattr(snapshot, "headers", lambda _: heads)
    monkeypatch.setattr(snapshot, "read_regions", lambda *_: ({h["number"]: [] for h in heads}, [], []))
    monkeypatch.setattr(snapshot, "project_data_path", lambda _: str(path) if has_hidden_track else None)
    monkeypatch.setattr(snapshot, "_mixer_window", lambda _: None)
    monkeypatch.setattr(snapshot, "_open_mixer", lambda *_: (object(), False))
    original_view = None if scenario == "unknown_original_view" else "Single"
    monkeypatch.setattr(snapshot, "_view", lambda _, view=None: calls.append(view) if view else original_view)
    monkeypatch.setattr(snapshot.ax, "title", lambda _: "Test Project - Tracks")
    monkeypatch.setattr(snapshot.ax, "attr", lambda el, key: el.get(key))
    monkeypatch.setattr(snapshot.ax, "find", lambda *args, **kwargs: None)
    monkeypatch.setattr(snapshot, "read_mixer", read_mixer)

    result = snapshot.take(object(), 123)

    assert calls == (["Tracks"] if original_view is None else ["Tracks", "All", "Single"])
    assert result["other_strips_complete"] is (scenario in ("no_hidden", "hidden", "replaced_hidden"))
    all_available = scenario not in ("unavailable", "unknown_original_view")
    expected = ["Shared"]
    if scenario == "replaced_hidden":
        expected.append("Live Reverb Aux")
    if all_available:
        expected.append("All-only bus")
    assert [strip["name"] for strip in result["other_strips"]] == expected
    if all_available:
        assert result["other_strips"][-1]["output"] == "Bus 9"
        assert result["other_strips"][-1]["mixer_view"] == "All"
        assert any("bypass" in warning for warning in result["warnings"])
    assert any("Mixer Tracks" in warning and "input row" in warning for warning in result["warnings"])
    assert any("Mixer All" in warning and "input row" in warning for warning in result["warnings"]) is all_available
    assert any("insert indices are unknown" in warning for warning in result["warnings"]) is all_available
    if has_hidden_track:
        assert result["hidden_tracks"] == [2]
    if scenario == "hidden":
        assert result["tracks"][1]["strip"]["instrument"] == {"name": "Piano"}
    if scenario == "replaced_hidden":
        assert result["tracks"][1]["strip"] is None
        assert result["other_strips"][1] == {"mixer_view": "All", "mixer_position": 2, **hidden_strip}
        assert any("Mixer All strip matches for hidden tracks [2]" in warning for warning in result["warnings"])
    assert any("mixer sends" in warning for warning in result["warnings"])
    if not result["other_strips_complete"]:
        assert any("Mixer All" in warning for warning in result["warnings"])

    from logic_mcp import server

    monkeypatch.setattr(server, "_snapshot", result)
    cached = server.logic_snapshot.__wrapped__(action="other_strips")
    assert cached["complete"] is result["other_strips_complete"]
    assert cached["strips"] == result["other_strips"]
    if scenario == "replaced_hidden":
        cached_tracks = server.logic_snapshot.__wrapped__(action="tracks")["tracks"]
        hidden = next(track for track in cached_tracks if track["number"] == 2)
        assert hidden["inserts"] is None
        assert hidden["sends"] is None
        assert hidden["mixer_warnings"] == ["No Mixer strip could be matched to this track."]


@pytest.mark.parametrize(("disclosing", "triangle_value", "expected_hidden"), [
    (False, None, [2, 3]), (None, "0", [2, 3]), (True, None, []), (None, None, []), (False, "1", []),
])
def test_saved_only_tracks_need_verified_collapsed_ancestry(monkeypatch, tmp_path, disclosing, triangle_value, expected_hidden):
    win = object()
    stack = {"AXDisclosing": disclosing}
    if triangle_value is not None:
        stack["triangle"] = {"value": triangle_value}
    heads = [{"number": 1, "name": "Stack", "state": "", "item": stack},
             {"number": 4, "name": "Following", "state": "", "item": {}}]
    saved = [
        {"number": number, "name": name, "object_id": number, "depth": depth, "parent": parent,
         "regions": [{"name": name, "start": "1.1.1.1"}] if number in (2, 3, 5) else []}
        for number, name, depth, parent in [(1, "Stack", 0, None), (2, "Nested stack", 1, 1),
                                           (3, "Child", 2, 2), (4, "Following", 0, None),
                                           (5, "Deleted top-level", 0, None)]
    ]
    data_path = tmp_path / "ProjectData"
    data_path.touch()
    (tmp_path / "MetaData.plist").write_bytes(b'<plist version="1.0"><dict/></plist>')
    track_strips = [{"name": h["name"]} for h in heads]
    all_strips = [{"name": f["name"]} for f in saved]

    def read_mixer(root, pid, mixer, view, only=None):
        if view == "Tracks":
            return track_strips, True
        assert only([s["name"] for s in all_strips]) == {1, 2, 4}
        return all_strips, True

    monkeypatch.setattr(snapshot.L, "main_window", lambda _: win)
    monkeypatch.setattr(snapshot.L, "tracks_area", lambda _: object())
    monkeypatch.setattr(snapshot, "headers", lambda _: heads)
    monkeypatch.setattr(snapshot, "read_regions", lambda *_: ({1: [], 4: []}, [], []))
    monkeypatch.setattr(snapshot, "project_data_path", lambda _: str(data_path))
    monkeypatch.setattr(snapshot, "read_file", lambda *_: {
        "tracks": saved, "mixer_order": [(f["object_id"], f["name"]) for f in saved],
    })
    monkeypatch.setattr(snapshot, "_open_mixer", lambda *_: (object(), False))
    monkeypatch.setattr(snapshot, "_view", lambda *_: "Tracks")
    monkeypatch.setattr(snapshot, "read_mixer", read_mixer)
    monkeypatch.setattr(snapshot.ax, "title", lambda _: "Test Project - Tracks")
    monkeypatch.setattr(snapshot.ax, "attr", lambda el, key: el.get(key))
    monkeypatch.setattr(snapshot.ax, "find", lambda el, **_: el.get("triangle"))
    monkeypatch.setattr(snapshot.ax, "value", lambda el: el.get("value"))

    result = snapshot.take(object(), 123)

    assert result["hidden_tracks"] == expected_hidden
    assert sum(len(track["regions"]) for track in result["tracks"]) == len(expected_hidden)
    assert [track["number"] for track in result["tracks"]] == [1, *expected_hidden, 4]
    assert result["tracks"][-1]["stack_parent"] is None
    assert result["tracks"][-1]["depth"] == 0
    assert "Deleted top-level" in [strip["name"] for strip in result["other_strips"]]
    unverified = [5] if expected_hidden else [2, 3, 5]
    assert any("collapsed" in warning and str(unverified) in warning for warning in result["warnings"])
