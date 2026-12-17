import pytest

from logic_mcp import snapshot


@pytest.mark.parametrize(("empty_y", "slot"), [(350, 2), (None, None)])
def test_send_slot_preserves_empty_rows(monkeypatch, empty_y, slot):
    ax = snapshot.ax
    monkeypatch.setattr(ax, "role", lambda e: e.get("role"))
    monkeypatch.setattr(ax, "desc", lambda e: e["desc"])
    monkeypatch.setattr(ax, "attr",
                        lambda e, key: e.get("kids", []) if key == ax.A_CHILDREN else e.get(key))
    monkeypatch.setattr(ax, "value", lambda e: False)
    monkeypatch.setattr(snapshot.screen, "element_rect", lambda e: (0, e["y"], 0, 0) if e["y"] is not None else None)
    def empty(y):
        return dict(role="AXButton", desc="send button", y=y)

    strip = {"kids": [empty(392), dict(role="AXGroup", desc="Bus 1", y=371,
                                      kids=[dict(desc="bypass")]),
                      empty(empty_y), dict(desc="send knob", y=373, AXValueDescription="-19.9")]}
    result = snapshot.read_strip(strip)
    assert result["sends"][0]["slot"] == slot
    assert result["sends"][0]["level_db"] == -19.9
    assert result["sends_complete"] is (empty_y is not None)
    strip["kids"].pop(2)
    assert snapshot.read_strip(strip)["sends"][0]["slot"] == 1


@pytest.mark.parametrize(("text", "position", "complete"), [
    (None, 373, False), ("not available", 373, False), ("−∞ dB", 373, True), (None, None, False),
])
def test_send_knob_presence_is_independent_of_level_readback(monkeypatch, text, position, complete):
    ax = snapshot.ax
    monkeypatch.setattr(ax, "role", lambda el: el.get("role"))
    monkeypatch.setattr(ax, "desc", lambda el: el["desc"])
    monkeypatch.setattr(ax, "attr",
                        lambda el, key: el.get("kids", []) if key == ax.A_CHILDREN else el.get(key))
    monkeypatch.setattr(ax, "value", lambda el: el.get("value"))
    monkeypatch.setattr(snapshot.screen, "element_rect", lambda el: (0, el["y"], 10, 10) if el["y"] else None)
    strip = {"kids": [
        {"role": "AXButton", "desc": "send button", "y": 350},
        {"role": "AXGroup", "desc": "B 1", "y": 371, "kids": [{"desc": "bypass", "value": False}]},
        {"desc": "send knob", "y": position, "AXValueDescription": text},
    ]}
    result = snapshot.read_strip(strip)
    if position is None:
        assert result["sends"] == []
        assert result["unclassified_slots"] == [{"name": "B 1", "enabled": True}]
    else:
        assert result["sends"] == [{"slot": 2, "bus": "Bus 1", "level_text": text,
                                    "level_db": None, "enabled": True}]
    assert result["inserts"] == []
    assert result["sends_complete"] is complete


def test_bypass_group_without_geometry_leaves_neighboring_slots_readable(monkeypatch):
    ax = snapshot.ax
    monkeypatch.setattr(ax, "role", lambda el: el.get("role"))
    monkeypatch.setattr(ax, "desc", lambda el: el["desc"])
    monkeypatch.setattr(ax, "attr",
                        lambda el, key: el.get("kids", []) if key == ax.A_CHILDREN else el.get(key))
    monkeypatch.setattr(ax, "value", lambda el: el.get("value"))
    monkeypatch.setattr(snapshot.screen, "element_rect",
                        lambda el: (0, el["y"], 10, 10) if "y" in el else None)
    strip = {"kids": [
        {"role": "AXGroup", "desc": "Unknown", "kids": [{"desc": "bypass", "value": True}]},
        {"role": "AXGroup", "desc": "Compressor", "y": 160, "kids": [{"desc": "bypass", "value": False}]},
        {"role": "AXGroup", "desc": "B 1", "y": 371, "kids": [{"desc": "bypass", "value": False}]},
        {"desc": "send knob", "y": 373, "AXValueDescription": "-12.0 dB"},
    ]}
    result = snapshot.read_strip(strip)
    assert result["unclassified_slots"] == [{"name": "Unknown", "enabled": False}]
    assert result["inserts"] == [{"y": 160, "name": "Compressor", "enabled": True}]
    assert result["sends"] == [{"slot": None, "bus": "Bus 1", "level_text": "-12.0 dB",
                                "level_db": -12.0, "enabled": True}]
    assert result["sends_complete"] is False
    assert result["insert_slots_complete"] is False


def test_unreadable_bypass_and_mixer_switches_remain_unknown(monkeypatch):
    ax = snapshot.ax
    monkeypatch.setattr(ax, "role", lambda el: el.get("role"))
    monkeypatch.setattr(ax, "desc", lambda el: el["desc"])
    monkeypatch.setattr(ax, "attr",
                        lambda el, key: el.get("kids", []) if key == ax.A_CHILDREN else el.get(key))
    monkeypatch.setattr(ax, "value", lambda el: el.get("value"))
    monkeypatch.setattr(snapshot.screen, "element_rect", lambda el: (0, el["y"], 10, 10) if "y" in el else None)
    strip = {"kids": [
        {"role": "AXGroup", "desc": "EQ", "y": 140, "kids": [{"desc": "bypass", "value": "off"}]},
        {"role": "AXGroup", "desc": "Compressor", "y": 160, "kids": [{"desc": "bypass"}]},
        {"role": "AXGroup", "desc": "Unknown effect", "kids": [{"desc": "bypass"}]},
        {"role": "AXGroup", "desc": "B 1", "y": 371, "kids": [{"desc": "bypass"}]},
        {"desc": "send knob", "y": 373, "AXValueDescription": "-12.0 dB"},
        {"desc": "mute"},
        {"desc": "solo", "value": "off"},
        {"role": "AXGroup", "desc": "Read", "kids": [{"desc": "automation"}]},
    ]}
    result = snapshot.read_strip(strip)
    assert result["unclassified_slots"] == [{"name": "Unknown effect", "enabled": None}]
    assert result["inserts"] == [{"y": 140, "name": "EQ", "enabled": True},
                                 {"y": 160, "name": "Compressor", "enabled": None}]
    assert result["sends"][0]["enabled"] is None
    assert result["sends"][0]["level_db"] == -12.0
    assert result["sends_complete"] is False
    assert result["mute"] is None
    assert result["solo"] is False
    assert result["automation_mode"] == "Read"
    assert result["automation_enabled"] is None
    assert result["unread_controls"] == ["automation", "bypass", "mute"]
