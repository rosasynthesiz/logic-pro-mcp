import json
import plistlib
import struct

import pytest

from logic_mcp.snapshot import read_file, write_json_exclusive


MISSING_METADATA = object()


def _chunk(tag: bytes, head: bytes, body: bytes) -> bytes:
    return tag[::-1] + head + struct.pack("<Q", len(body)) + body


def _snapshot_records(tag, key, body, family=0):
    head = bytearray(24)
    head[2] = family
    struct.pack_into("<I", head, 6, key)
    return _chunk(tag, bytes(head), bytes(body))


def _snapshot_project(tmp_path, region_ticks, signatures=((38400, 4, 0),), *,
                      audio=False, definition="full", samples=48000):
    data = bytearray(24)
    for i, name in enumerate((b"Parent", b"Hidden"), 1):
        channel = bytearray(160 + len(name))
        struct.pack_into("<H", channel, 0, 0x0520)
        struct.pack_into("<H", channel, 82, i)
        struct.pack_into("<H", channel, 158, len(name))
        channel[160:] = name
        data += _snapshot_records(b"Envi", i, channel)
        track = bytearray(16)
        struct.pack_into("<I", track, 8, i)
        track[14] = i - 1
        data += _snapshot_records(b"Trak", 4, track)

    signature_rows = bytearray()
    for tick, numerator, bar_index in signatures:
        event = bytearray(32)
        event[0], event[11], event[12] = 0x30, 2, numerator
        event[23] = 0x80
        struct.pack_into("<I", event, 4, tick)
        struct.pack_into("<I", event, 24, bar_index)
        signature_rows += event
    data += _snapshot_records(b"EvSq", 0, signature_rows, family=1)

    if audio and definition == "full":
        sample = bytearray(82)
        struct.pack_into("<I", sample, 22, samples)
        struct.pack_into("<H", sample, 74, 6)
        sample[76:82] = b"Pickup"
        data += _snapshot_records(b"AuRg", 80, sample)
    elif not audio and definition != "missing":
        midi = bytearray(88 if definition == "full" else 24)
        struct.pack_into("<H", midi, 16, 6)
        midi[18:24] = b"Pickup"
        if definition == "full":
            struct.pack_into("<I", midi, 84, 3840)
        data += _snapshot_records(b"MSeq", 80, midi, family=0x17)

    region_rows = bytearray()
    for tick in region_ticks:
        event = bytearray(48)
        event[0], event[12], event[23], event[39] = 0x24 if audio else 0x20, 1, 0x80, 0x80
        struct.pack_into("<I", event, 4, tick)
        struct.pack_into("<H", event, 20, 2)
        struct.pack_into("<I", event, 44 if audio else 32, 80)
        region_rows += event
    data += _snapshot_records(b"EvSq", 4, region_rows, family=0x17)
    path = tmp_path / "ProjectData"
    path.write_bytes(data)
    return path


def test_saved_region_positions_keep_pickups_and_meter_change_boundaries(tmp_path):
    path = _snapshot_project(tmp_path, [30719, 30720, 34559, 34560, 42239, 42240, 45120],
                             signatures=((38400, 4, 0), (46080, 3, 2)))
    regions = read_file(str(path))["tracks"][1]["regions"]
    assert [region["start_tick"] for region in regions] == [30719, 30720, 34559, 34560, 42239, 42240, 45120]
    assert [region["start"] for region in regions] == [
        None, None, None, "1.1.1.1", "2.4.4.240", "3.1.1.1", "4.1.1.1"]
    assert [region["end"] for region in regions[:2]] == [None, "1.1.1.1"]
    assert regions[1]["start_bar"] is None
    assert regions[1]["end_tick"] == 34560
    assert regions[1]["name"] == "Pickup"
    assert regions[1]["muted"] is True


def test_saved_regions_survive_when_no_meter_can_be_read(tmp_path):
    path = _snapshot_project(tmp_path, [34560], signatures=((38400, 0, 0),))
    regions = read_file(str(path))["tracks"][1]["regions"]
    assert [(region["name"], region["start"], region["end"]) for region in regions] == [("Pickup", None, None)]


def test_saved_audio_pickup_keeps_its_length_and_does_not_infer_the_meter(tmp_path):
    path = _snapshot_project(tmp_path, [30720, 34560, 42240],
                             signatures=((38400, 0, 0), (46080, 3, 2)), audio=True)
    regions = read_file(str(path), sample_rate=48000)["tracks"][1]["regions"]
    assert [region["start"] for region in regions] == [None, None, "3.1.1.1"]
    assert [region["start_tick"] for region in regions] == [30720, 34560, 42240]
    assert [(region["type"], region["length_seconds"]) for region in regions] == [("audio region", 1.0)] * 3


def test_saved_regions_do_not_infer_a_meter_across_an_unreadable_change(tmp_path):
    path = _snapshot_project(tmp_path, [42239, 42240, 45119, 45120],
                             signatures=((38400, 4, 0), (46080, 0, 2), (48960, 3, 3)))
    regions = read_file(str(path))["tracks"][1]["regions"]
    assert [region["start"] for region in regions] == ["2.4.4.240", None, None, "4.1.1.1"]


@pytest.mark.parametrize(("audio", "tick", "rate", "definition", "samples", "complete"), [
    (False, 30720, None, "full", 48000, False),
    (False, 34560, None, "full", 48000, True),
    pytest.param(False, 34560, MISSING_METADATA, "full", 48000, True, id="midi-without-metadata"),
    (False, 34560, None, "missing", 48000, False),
    (False, 34560, None, "truncated", 48000, False),
    (True, 34560, None, "full", 48000, False),
    pytest.param(True, 34560, MISSING_METADATA, "full", 48000, False, id="audio-without-metadata"),
    (True, 34560, 0, "full", 48000, False),
    (True, 34560, -48000, "full", 48000, False),
    (True, 34560, "invalid", "full", 48000, False),
    (True, 34560, float("inf"), "full", 48000, False),
    (True, 34560, 48000, "missing", 48000, False),
    (True, 34560, 48000, "full", 0, False),
    (True, 34560, 48000, "full", 48000, True),
    (True, 34560, 48000, "full", 1, True),
    (True, 30720, 48000, "full", 48000, False),
])
def test_saved_region_timing_requires_a_start_and_extent(monkeypatch, tmp_path, audio, tick, rate,
                                                         definition, samples, complete):
    from logic_mcp import server, snapshot

    path = _snapshot_project(tmp_path, [tick], audio=audio, definition=definition, samples=samples)
    if rate is not MISSING_METADATA:
        (tmp_path / "MetaData.plist").write_bytes(plistlib.dumps({} if rate is None else {"SampleRate": rate}))
    monkeypatch.setattr(snapshot.L, "main_window", lambda _: object())
    monkeypatch.setattr(snapshot.L, "tracks_area", lambda _: object())
    monkeypatch.setattr(snapshot, "headers", lambda _: [{"number": 1, "name": "Parent", "state": "",
                                                         "item": {"AXDisclosing": False}}])
    monkeypatch.setattr(snapshot, "read_regions", lambda *_: ({1: []}, [], []))
    monkeypatch.setattr(snapshot, "project_data_path", lambda _: str(path))
    monkeypatch.setattr(snapshot, "_mixer_window", lambda _: None)
    monkeypatch.setattr(snapshot, "_open_mixer", lambda *_: (object(), False))
    monkeypatch.setattr(snapshot, "_view", lambda *args: "Tracks")
    monkeypatch.setattr(snapshot.ax, "title", lambda _: "Test Project - Tracks")
    monkeypatch.setattr(snapshot.ax, "attr", lambda el, key: el.get(key))
    monkeypatch.setattr(snapshot.ax, "find", lambda *args, **kwargs: None)

    def read_mixer(root, pid, win, view, only=None):
        if view == "Tracks":
            return [{"name": "Parent"}], True
        assert only(["Parent", "Hidden"]) == {1}
        return [{"name": "Parent", "unread": True}, {"name": "Hidden"}], True

    monkeypatch.setattr(snapshot, "read_mixer", read_mixer)
    result = snapshot.take(object(), 123)
    track = result["tracks"][1]
    assert track["hidden_in_stack"] is True
    assert track["regions_source"] == "last save"
    region = track["regions"][0]
    assert region["start_tick"] == tick
    assert track["regions_complete"] is complete
    assert any("saved region timing" in warning and "[2]" in warning for warning in result["warnings"]) is not complete
    if rate is MISSING_METADATA:
        assert any("sample-rate metadata" in warning for warning in result["warnings"])
    if audio and definition == "full":
        assert region["length_samples"] == samples
        if isinstance(rate, (int, float)) and 0 < rate < float("inf") and samples:
            assert region["length_seconds"] == pytest.approx(samples / rate)
        else:
            assert region.get("length_seconds") is None
    if not audio and definition == "full":
        assert region["end_tick"] == tick + 3840

    monkeypatch.setattr(server, "_snapshot", result)
    cached = server.logic_snapshot.__wrapped__(action="regions", track=2)
    assert cached["regions_complete"] is complete
    assert cached["regions"] == [region]
    assert cached["hidden_in_stack"] is True
    assert cached["regions_source"] == "last save"
    assert cached["project_last_saved"] == result["project_last_saved"]
    assert cached["project_last_saved"] is not None
    live = server.logic_snapshot.__wrapped__(action="regions", track=1)
    assert live["regions"] == []
    assert "regions_source" not in live
    assert "project_last_saved" not in live


def test_snapshot_file_is_private_and_does_not_replace_existing_file(tmp_path):
    output = tmp_path / "snapshot.json"

    assert write_json_exclusive(str(output), {"tracks": []}) == str(output)
    assert json.loads(output.read_text(encoding="utf-8")) == {"tracks": []}
    assert output.stat().st_mode & 0o777 == 0o600

    with pytest.raises(FileExistsError):
        write_json_exclusive(str(output), {"replacement": True})
    assert json.loads(output.read_text(encoding="utf-8")) == {"tracks": []}


def test_snapshot_file_does_not_follow_symlink(tmp_path):
    target = tmp_path / "target.json"
    target.write_text("keep", encoding="utf-8")
    link = tmp_path / "snapshot.json"
    link.symlink_to(target)

    with pytest.raises(FileExistsError):
        write_json_exclusive(str(link), {"tracks": []})
    assert target.read_text(encoding="utf-8") == "keep"


def test_invalid_zero_numerator_time_signature_is_ignored(tmp_path):
    head = bytearray(24)
    head[2] = 1
    body = bytearray(16)
    body[0] = 0x30
    body[12] = 0
    project = tmp_path / "ProjectData"
    project.write_bytes(bytes(24) + _chunk(b"EvSq", bytes(head), bytes(body)))

    assert read_file(str(project)) == {"tracks": [], "mixer_order": []}


def test_malformed_chunk_length_is_rejected(tmp_path):
    head = bytes(24)
    project = tmp_path / "ProjectData"
    project.write_bytes(bytes(24) + b"qSvE" + head + struct.pack("<Q", 100) + b"short")

    with pytest.raises(ValueError, match="bad chunk length"):
        read_file(str(project))


def test_unreadable_live_headers_do_not_produce_empty_success(monkeypatch):
    from logic_mcp import snapshot
    monkeypatch.setattr(snapshot.L, "main_window", lambda _: object())
    monkeypatch.setattr(snapshot.L, "tracks_area", lambda _: object())
    monkeypatch.setattr(snapshot.L, "track_items", lambda _: [])
    monkeypatch.setattr(snapshot.ax, "children", lambda _: [])
    with pytest.raises(RuntimeError, match="track headers"):
        snapshot.take(object(), 123)
