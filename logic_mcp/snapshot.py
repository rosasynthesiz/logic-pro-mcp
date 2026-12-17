"""Read-only whole-project snapshot for Logic Pro 13.

Joins three sources, because no single one is complete on Logic 13:
  * arrangement window  -> track numbers, names, regions (live)
  * Mixer window        -> fader dB, pan, mute/solo, inserts + bypass, sends, output, automation mode (live)
  * saved ProjectData   -> stack parents, and the regions of tracks hidden in collapsed stacks (last save)

It changes only what is on screen: it opens/resizes the Mixer, switches it between Tracks and All, and
scrolls it (plug-in names exist in Accessibility only for strips that have been on screen at a readable
size). It never touches a fader, plug-in, region, stack or save.

ProjectData layout notes (format observations):
  chunks    24-byte file header, then tag[4] reversed, head[24], u64 length, body; key = u32 head[6:10]
  Envi      channel object: mixer order u16@82, name length u16@158, name@160, kind 0x0520 @0
  Trak      key 4 = the arrangement's track list in order: channel object u32@8, stack depth u8@14
  EvSq      16-byte rows, row[7]&0x80 = continuation. Key 4 in family 0x17 is the arrangement; row type
            0x20 = MIDI/folder region, 0x24 = audio region: position u32@4, muted = row[12]&1,
            second row: track number u16@4, third row: what it refers to
  EvSq      family 1 = time signatures: position u32@4, denominator 2^row[11], numerator row[12]
"""
from __future__ import annotations

from collections import Counter
from urllib.parse import unquote, urlsplit
import os
import json
import math
import re
import struct
import time

from .channels import ax, ax_logic as L, screen

TRACK_RE = re.compile(r"^Track (\d+) [“\"](.*)[”\"](.*)$", re.S)
SIGNATURE_BAR_ONE_TICK = 38400
REGION_SIGNATURE_OFFSET = 3840


def _positive_finite_number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if 0 < number < math.inf else None


def _chunks(data: bytes):
    i = 24
    while i + 36 <= len(data):
        size = struct.unpack("<Q", data[i + 28:i + 36])[0]
        if i + 36 + size > len(data):
            raise ValueError(f"bad chunk length at {i}")
        yield data[i:i + 4][::-1], data[i + 4:i + 28], data[i + 36:i + 36 + size]
        i += 36 + size


def read_file(project_data: str, sample_rate: float | None = None) -> dict:
    """Tracks (with stack parents and regions) and mixer order from a saved ProjectData file."""
    rate = _positive_finite_number(sample_rate)

    def u32(b, i):
        return struct.unpack("<I", b[i:i + 4])[0]

    def text(b, i):
        n = struct.unpack("<H", b[i:i + 2])[0]
        return b[i + 2:i + 2 + n].decode("utf-8", "replace"), i + 2 + n + n % 2

    def events(b):
        out: list[list[bytes]] = []
        for i in range(0, len(b) - 15, 16):
            row = b[i:i + 16]
            if row[7] & 0x80 and out:
                out[-1].append(row)
            else:
                out.append([row])
        return out

    with open(project_data, "rb") as f:
        data = f.read()
    env, order, rows, seqs, defs, audio = {}, [], [], {}, {}, {}
    signatures: list[tuple[int, tuple[int, int, int] | None]] = []
    for tag, head, body in _chunks(data):
        key = u32(head, 6)
        if tag == b"Envi" and len(body) > 162:
            env[key] = text(body, 158)[0]
            if body[:2] == b"\x20\x05":
                order.append((struct.unpack("<H", body[82:84])[0], key))
        elif tag == b"Trak" and key == 4 and len(body) >= 16:
            rows.append((u32(body, 8), body[14]))
        elif tag == b"EvSq" and head[2] == 0x17:
            seqs[key] = body
        elif tag == b"MSeq" and head[2] == 0x17:
            defs[key] = body
        elif tag == b"AuRg":
            audio[(key, struct.unpack("<H", head[10:12])[0])] = body
        elif tag == b"EvSq" and head[2] == 1 and key == 0:
            for e in events(body):
                if e[0][0] != 0x30:
                    continue
                first = not signatures
                at = SIGNATURE_BAR_ONE_TICK if first else u32(e[0], 4)
                meter = None
                if len(e) >= 2 and e[0][12] > 0 and e[0][11] <= 11:
                    meter = (e[0][12], 1 << e[0][11], 0 if first else u32(e[1], 8))
                # A malformed change ends the range where the previous meter is known.
                signatures.append((at, meter))
    signatures.sort(key=lambda entry: entry[0])

    def position(tick):
        p = tick + REGION_SIGNATURE_OFFSET  # Region ticks are offset by one 4/4 bar from signature ticks.
        # The saved meter mapping starts at bar 1. Keep earlier raw ticks without assuming a pickup meter.
        anchor = next((entry for entry in reversed(signatures) if SIGNATURE_BAR_ONE_TICK <= entry[0] <= p), None)
        if anchor is None or anchor[1] is None:
            return None, None
        at, (num, den, bar0) = anchor
        beat = 3840 // den
        n, r = divmod(p - at, num * beat)
        b, r = divmod(r, beat)
        d, t = divmod(r, 240)
        bar = bar0 + n + 1
        return f"{bar}.{b + 1}.{d + 1}.{t + 1}", bar

    regions: dict[int, list[dict]] = {}
    for e in events(seqs.get(4, b"")):
        if e[0][0] not in (0x20, 0x24) or len(e) < 3:
            continue
        pos = u32(e[0], 4)
        x = {"start_tick": pos, "muted": bool(e[0][12] & 1)}
        x["start"], x["start_bar"] = position(pos)
        if e[0][0] == 0x20:
            ref = u32(e[2], 0)
            definition = defs.get(ref, b"")
            if len(definition) >= 18:
                x["name"], after = text(definition, 16)
                if len(definition) >= after + 64:
                    x["end_tick"] = pos + u32(definition, after + 60)
                    x["end"], x["end_bar"] = position(x["end_tick"])
            inner = events(seqs.get(ref, b""))
            x["type"] = "take folder" if any(i[0][0] in (0x20, 0x24) for i in inner) else "midi region"
        else:
            body = audio.get((u32(e[2], 12), u32(e[2], 8)), b"")
            x["type"] = "audio region"
            if len(body) >= 76:
                x["name"] = text(body, 74)[0]
            if len(body) >= 26:
                x["length_samples"] = u32(body, 22)
                if rate is not None:
                    seconds = _positive_finite_number(x["length_samples"] / rate)
                    if seconds is not None:
                        x["length_seconds"] = round(seconds, 3) or seconds
        regions.setdefault(struct.unpack("<H", e[1][4:6])[0], []).append(x)
    tracks, stack = [], []
    for number, (oid, depth) in enumerate(rows, 1):
        del stack[depth:]
        tracks.append({"number": number, "name": env.get(oid), "object_id": oid, "depth": depth,
                       "parent": stack[-1] if stack else None, "regions": regions.get(number, [])})
        stack.append(number)
    return {"tracks": tracks, "mixer_order": [(k, env[k]) for _, k in sorted(order)]}


def write_json_exclusive(path: str, value: dict) -> str:
    """Create a private JSON file without following or replacing an existing path."""
    path = os.path.abspath(os.path.expanduser(path))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=1)
            f.write("\n")
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _document_path(win) -> str | None:
    doc = str(ax.attr(win, "AXDocument") or "")
    if os.path.isabs(doc):
        return os.path.normpath(doc)
    try:
        url = urlsplit(doc)
    except ValueError:
        return None
    if url.scheme != "file" or url.netloc.lower() not in ("", "localhost"):
        return None
    path = unquote(url.path)
    return os.path.normpath(path) if os.path.isabs(path) else None


def project_data_path(win) -> str | None:
    """ProjectData of the alternative named in the window title."""
    import plistlib
    root = _document_path(win)
    if not root:
        return None
    alts = os.path.join(root, "Alternatives")
    if not os.path.isdir(alts):
        return None
    ids = sorted(d for d in os.listdir(alts) if d.isdecimal() and os.path.isfile(os.path.join(alts, d, "ProjectData")))
    if len(ids) == 1:
        return os.path.join(alts, ids[0], "ProjectData")
    try:
        with open(os.path.join(root, "Resources", "ProjectInformation.plist"), "rb") as f:
            names = plistlib.load(f).get("VariantNames", {})
    except (OSError, ValueError):
        return None
    title = str(ax.title(win) or "")
    hits = [i for i in ids if f" - {names.get(str(int(i)))} - " in title]
    return os.path.join(alts, hits[0], "ProjectData") if len(hits) == 1 else None


def headers(win) -> list[dict]:
    out, seen = [], set()
    for item in L.track_items(win):
        m = TRACK_RE.match(str(ax.desc(item) or ""))
        if m and int(m.group(1)) not in seen:
            seen.add(int(m.group(1)))
            out.append({"number": int(m.group(1)), "name": m.group(2), "item": item,
                        "state": m.group(3).strip(", ")})
    return out


_POS = r"(?:(\d+) bars? ?)(?:(\d+) beats? ?)?(?:(\d+) divisions? ?)?(?:(\d+) ticks? ?)?"
_START, _END = re.compile("starts at " + _POS), re.compile("ends at " + _POS)
_KIND = re.compile(r", (MIDI region|Audio region|Take folder|Take|[A-Z][\w -]{2,30})\. ")


def _pos(m):
    """'bar.beat.division.tick', each counted from 1 the way Logic's position display does."""
    return ".".join(str(int(g) if g else 1) for g in m.groups()) if m else None


def read_regions(area, heads) -> tuple[dict[int, list[dict]], list[dict], list[int | None] | None]:
    """Read mapped regions, populated unmapped lanes, and tracks with unreadable lanes.

    A lane belongs to the header at the same height because its description can name a different
    track on Logic 13. Unavailable timing is reported as null. The unreadable-lane list is None
    when the canvas itself could not be read, and contains None for any lane without a known track.
    """
    # A successful empty AXChildren array is distinct from an unavailable attribute.
    lanes = ax.attr(area, ax.A_CHILDREN)
    if lanes is None:
        return {}, [], None
    rows = {}
    for head in heads:
        r = screen.element_rect(head["item"])
        if r:
            rows[round(r[1])] = head["number"]
    out: dict[int, list[dict]] = {}
    unmapped: list[dict] = []
    unread_lanes: list[int | None] = []
    for lane in lanes:
        if ax.role(lane) not in ("AXLayoutArea", "AXLayoutItem"):
            continue
        r = screen.element_rect(lane)
        number = rows.get(round(r[1])) if r else None
        children = ax.attr(lane, ax.A_CHILDREN)
        if children is None:
            unread_lanes.append(number)
            continue
        regions = out.setdefault(number, []) if number is not None else []
        for el in children:
            name = str(ax.desc(el) or ax.title(el) or "")
            hlp = str(ax.attr(el, "AXHelp") or "")
            start = _START.search(hlp)
            if start is None and (not name or ax.role(el) not in ("AXLayoutItem", "AXImage", "AXGroup")):
                continue
            muted = False
            if name.endswith(", muted"):
                name, muted = name[:-7], True
            end, kind = _END.search(hlp), _KIND.search(hlp)
            regions.append({
                "name": name, "start": _pos(start), "end": _pos(end),
                "start_bar": int(start.group(1)) if start else None,
                "end_bar": int(end.group(1)) if end else None,
                "length": str(ax.attr(el, "AXSizeDescription") or "").strip() or None,
                "muted": muted, "type": kind.group(1).lower() if kind else None})
        if number is None and regions:
            unmapped.append({"label": str(ax.desc(lane) or "") or None, "regions": regions})
    for regions in out.values():
        regions.sort(key=lambda r: (r["start"] is None, [int(n) for n in r["start"].split(".")]
                                    if r["start"] else []))
    return out, unmapped, unread_lanes


def _project_title(win):
    return str(ax.title(win) or "").removesuffix(" - Tracks")


def _ambiguous_project_title(windows, arrangement, doc):
    project = _project_title(arrangement)
    same_title = [w for w in windows if _project_title(w) == project]
    return len(same_title) > 1 and (doc is None or any(_document_path(w) != doc for w in same_title))


def _mixer_window(windows, arrangement, doc):
    mixers = [w for w in windows if str(ax.title(w) or "").endswith(" - Mixer")]
    if not mixers:
        return None
    if doc is not None:
        match = next((w for w in mixers if _document_path(w) == doc), None)
        if match is not None:
            return match
    title = _project_title(arrangement) + " - Mixer"
    candidates = [w for w in mixers if ax.title(w) == title]
    if len(candidates) != 1 or _ambiguous_project_title(windows, arrangement, doc):
        raise RuntimeError("Could not identify this project's Mixer. Close other project windows and try again")
    mixer = candidates[0]
    mixer_doc = _document_path(mixer)
    if doc is not None and mixer_doc is not None and mixer_doc != doc:
        raise RuntimeError("The Mixer belongs to a different project document")
    if mixer_doc is not None and doc is None:
        for w in windows:
            if (str(ax.title(w) or "").endswith(" - Tracks") and _project_title(w) != _project_title(arrangement)
                    and _document_path(w) == mixer_doc):
                raise RuntimeError("The Mixer belongs to a different project document")
    return mixer


def _open_mixer(root, arrangement):
    doc = _document_path(arrangement)
    windows = ax.windows(root)
    win = _mixer_window(windows, arrangement, doc)
    opened = win is None
    if opened:
        if _ambiguous_project_title(windows, arrangement, doc):
            raise RuntimeError("Could not safely open the Mixer with multiple projects of the same name open")
        main = ax.attr(root, "AXMainWindow")
        main_doc = _document_path(main) if main is not None else None
        if doc is not None and main_doc is not None and main_doc != doc:
            raise RuntimeError("Could not safely open the Mixer while another project is active")
        other_projects = [w for w in windows if w != arrangement and (str(ax.title(w) or "").endswith(" - Tracks")
                          or _document_path(w) is not None) and (doc is None or _document_path(w) != doc)]
        active_matches = main is not None and ((doc is not None and main_doc == doc)
                                               or _project_title(main) == _project_title(arrangement))
        if other_projects and not active_matches:
            raise RuntimeError("Could not safely open the Mixer without confirming the active project")
        ax.press_menu(root, "Window", "Open Mixer")
        for _ in range(30):
            time.sleep(0.2)
            win = _mixer_window(ax.windows(root), arrangement, doc)
            if win is not None:
                break
    if win is None:
        raise RuntimeError("the Mixer window did not open")
    import ApplicationServices as AS
    import Quartz
    b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    for name, kind, val in (("AXPosition", AS.kAXValueCGPointType, Quartz.CGPoint(46, 31)),
                            ("AXSize", AS.kAXValueCGSizeType,
                             Quartz.CGSize(b.size.width - 46, b.size.height - 31))):
        AS.AXUIElementSetAttributeValue(win, name, AS.AXValueCreate(kind, val))
    time.sleep(0.6)
    return win, opened


def _view(mixer, want: str | None = None) -> str | None:
    """The Mixer's Single/Tracks/All view; switches it when `want` is given."""
    active = set()
    for b in ax.find_all(mixer, lambda e: ax.role(e) == "AXRadioButton", max_depth=12, limit=20):
        name = ax.desc(b) or ax.title(b)
        if name in ("Single", "Tracks", "All"):
            if L._truthy(ax.value(b)) is True:
                active.add(name)
            elif name == want:
                ax.press(b)
                time.sleep(1.0)
    return next(iter(active)) if len(active) == 1 else None


def _strip_area(mixer):
    return next((e for e in ax.find_all(mixer, lambda e: ax.role(e) == "AXLayoutArea", max_depth=6)
                 if ax.desc(e) == "Mixer"), None)


def _numeric_text(text):
    return str(text if text is not None else "").replace("−", "-").replace("dB", "").replace(",", ".").strip()


def _number(text):
    t = _numeric_text(text)
    if t in ("-∞", "-inf"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _pan_value(description, value) -> float | None:
    text = str(description or "").strip().upper()
    if text in ("C", "CENTER", "CENTRE"):
        return 0.0
    direction = re.fullmatch(r"([LR])\s*(\d+(?:[.,]\d+)?)", text)
    if direction:
        amount = float(direction[2].replace(",", "."))
        pan = -amount if direction[1] == "L" else amount
    else:
        pan = _number(text)
    if pan is not None and -64 <= pan <= 63:
        return pan
    pan = _number(value)
    return pan if pan is not None and -64 <= pan <= 63 else None


def _is_input_slot(desc, help_text):
    return desc == "input" or help_text.startswith("Input slot")


def _input_row(strip) -> tuple[float | None, bool]:
    children = ax.attr(strip, ax.A_CHILDREN)
    if children is None:
        return None, False
    for child in children:
        if _is_input_slot(ax.desc(child), str(ax.attr(child, "AXHelp") or "")):
            rect = screen.element_rect(child)
            if rect is not None:
                return rect[1], True
    return None, True


def read_strip(el) -> dict:
    """One mixer strip. Slots are classified by neighbours and geometry, not by child order."""
    children = ax.attr(el, ax.A_CHILDREN)
    if children is None:
        return {"name": None, "unread": True, "mixer_warnings": ["Could not read the Mixer strip controls."]}
    s: dict = {"name": None}
    groups, knobs, empty_sends = [], [], []
    sends, inserts, unclassified = [], [], []
    empty_fx = set()
    unread_controls = set()
    sends_complete = True
    send_slots_complete = insert_slots_complete = True
    unpositioned_knob = False
    for c in children:
        role, desc = ax.role(c), str(ax.desc(c) or "")
        hlp = str(ax.attr(c, "AXHelp") or "")
        if desc == "name":
            s["name"] = ax.value(c)
        elif desc in ("mute", "solo"):
            s[desc] = L._truthy(ax.value(c))
            if s[desc] is None:
                unread_controls.add(desc)
        elif desc == "volume fader":
            s["volume_text"] = ax.attr(c, "AXValueDescription")
            s["volume_db"] = _number(s["volume_text"])
        elif desc in ("pan", "stereo pan"):
            s["pan"], s["pan_kind"] = _pan_value(ax.attr(c, "AXValueDescription"), ax.value(c)), desc
            if s["pan"] is None:
                unread_controls.add("pan")
        elif role == "AXButton" and desc == "send button":
            rect = screen.element_rect(c)
            if rect is None:
                sends_complete = False
                send_slots_complete = False
            else:
                empty_sends.append(rect[1])
        elif desc == "send knob":
            rect = screen.element_rect(c)
            if rect is None:
                unpositioned_knob = True
                send_slots_complete = False
            else:
                knobs.append((rect[1], ax.attr(c, "AXValueDescription")))
        elif desc == "track stack":
            s["is_stack"] = True
        elif hlp.startswith("Output slot"):
            s["output"] = None if desc == "output" else desc
        elif hlp.startswith("Audio Effect slot"):
            rect = screen.element_rect(c)
            if rect is not None:
                empty_fx.add(rect[1])
            else:
                insert_slots_complete = False
        elif _is_input_slot(desc, hlp):
            rect = screen.element_rect(c)
            s["input_y"], s["input"] = rect[1] if rect is not None else None, None if desc == "input" else desc
        elif role == "AXGroup":
            group_children = ax.attr(c, ax.A_CHILDREN)
            if group_children is None:
                rect = screen.element_rect(c)
                unclassified.append({"name": desc or ax.title(c), "enabled": None,
                                     "screen_y": rect[1] if rect is not None else None})
                sends_complete = False
                send_slots_complete = insert_slots_complete = False
                s["mixer_warnings"] = ["Could not read some Mixer group controls. Their slots are unclassified "
                                       "and insert and send indices are uncertain."]
                continue
            kids = {ax.desc(k): ax.value(k) for k in group_children}
            if "automation" in kids:
                mode, _, rest = desc.partition(",")
                s["automation_mode"] = mode
                s["automation_enabled"] = True if "enabled" in rest else False if "disabled" in rest else None
                if s["automation_enabled"] is None:
                    unread_controls.add("automation")
            elif "bypass" in kids:
                rect = screen.element_rect(c)
                bypassed = L._truthy(kids["bypass"])
                enabled = not bypassed if bypassed is not None else None
                if enabled is None:
                    unread_controls.add("bypass")
                if rect is None:
                    unclassified.append({"name": desc, "enabled": enabled})
                    sends_complete = False
                    send_slots_complete = insert_slots_complete = False
                else:
                    groups.append((rect[1], desc, enabled))
    for y, name, on in sorted(groups, key=lambda group: (group[0], group[1])):
        knob_index = next((j for j, (ky, _) in enumerate(knobs) if abs(ky - y) < 6), None)
        if knob_index is not None:
            _, level_text = knobs.pop(knob_index)
            level_db = _number(level_text)
            if level_db is not None and not math.isfinite(level_db):
                level_db = None
            if on is None or (level_db is None and _numeric_text(level_text) not in ("-∞", "-inf")):
                sends_complete = False
            bus = re.sub(r"^B (\d+)$", r"Bus \1", name)
            # Rows increase downwards. Include holes above this destination,
            # excluding the trailing button Logic exposes for adding a send.
            slot = len(sends) + 1 + sum(row < y - 6 for row in empty_sends)
            sends.append({"slot": slot, "bus": bus, "level_text": level_text,
                          "level_db": level_db, "enabled": on})
        elif unpositioned_knob:
            unclassified.append({"name": name, "enabled": on})
        else:
            inserts.append({"y": y, "name": name, "enabled": on})
    s["sends"], s["inserts"] = sends, inserts
    s["empty_fx_rows"] = sorted(empty_fx)
    s["sends_complete"] = sends_complete and not knobs and not unpositioned_knob
    if not send_slots_complete or knobs:
        s["send_slots_complete"] = False
        for send in sends:
            send["slot"] = None
    if not insert_slots_complete:
        s["insert_slots_complete"] = False
    if unclassified:
        s["unclassified_slots"] = unclassified
    if unread_controls:
        s["unread_controls"] = sorted(unread_controls)
    return s


def read_mixer(root, pid: int, win, view: str, only=None) -> tuple[list[dict], bool]:
    """Every strip of one Mixer view in order, or just those at the positions `only(names)` returns."""
    import Quartz
    _view(win, view)
    if _view(win) != view:
        raise RuntimeError(f"Logic did not confirm the Mixer {view} view")
    area = _strip_area(win)
    if area is None:
        raise RuntimeError("the Mixer publishes no strips")
    strips = ax.attr(area, ax.A_CHILDREN)
    if strips is None:
        raise RuntimeError(f"Could not read the Mixer {view} strip list")
    got = {}
    names = [ax.value(ax.find(e, role_="AXTextField", desc_="name", max_depth=1)) for e in strips]
    wanted = set(range(len(strips)) if only is None else only(names))
    if not wanted:
        return [{"name": name, "unread": True} for name in names], True
    r = screen.element_rect(win)
    if r is None:
        raise RuntimeError("Logic did not expose the Mixer window geometry")
    input_rows, checked_reference = [], set()
    unread_reference = False
    pt = Quartz.CGPoint(r[0] + r[2] / 2, r[1] + r[3] - 28)      # the name row: scrolls, edits nothing

    def scroll(dx):
        # A scroll goes to the window under the pointer, so that is what has to be Logic's. Frontmost is
        # asked for but not required: a pending macOS dialog elsewhere on screen can hold it.
        L.raise_app(root, win, pid, timeout=1.0)
        if not L.owns_point(pid, pt.x, pt.y):
            raise RuntimeError("another window covers the Mixer's name row; nothing was scrolled")
        back = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        Quartz.CGWarpMouseCursorPosition(pt)
        try:
            time.sleep(0.1)
            ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitPixel, 2, 0, int(dx))
            Quartz.CGEventSetLocation(ev, pt)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(0.5)
        finally:
            Quartz.CGWarpMouseCursorPosition(back)

    scroll(100000)
    for _ in range(200):
        for i, el in enumerate(strips):
            read_requested = i in wanted and i not in got
            find_reference = only is not None and not input_rows and i not in wanted and i not in checked_reference
            if not (read_requested or find_reference):
                continue
            x = screen.element_rect(el)
            if x is None or x[0] < r[0] + 70 or x[0] + x[2] > r[0] + r[2]:
                continue
            if read_requested:
                got[i] = read_strip(el)
                if got[i]["name"] is None:
                    got[i]["name"] = names[i]
                input_y = got[i].get("input_y")
                unread_reference |= got[i].get("unread", False)
            else:
                checked_reference.add(i)
                input_y, reference_read = _input_row(el)
                unread_reference |= not reference_read
            if input_y is not None:
                input_rows.append(input_y)
        if len(got) == len(wanted) and (only is None or input_rows or not any(s.get("inserts") for s in got.values())):
            break
        anchor = next(((el, rect[0]) for el in strips if (rect := screen.element_rect(el)) is not None), None)
        if anchor is None:
            break
        el, before = anchor
        scroll(-(r[2] - 250))
        after = screen.element_rect(el)
        if after is not None and after[0] == before:
            break
    scroll(100000)
    # The Input/Instrument row sits at one y on every strip: a plug-in there is the instrument,
    # above it a MIDI effect, below it an audio effect.
    input_rows.sort()
    row = input_rows[len(input_rows) // 2] if input_rows else None
    for s in got.values():
        if s.get("unread"):
            continue
        s.pop("input_y", None)
        empty_fx = s.pop("empty_fx_rows")
        fx, midi, inst = [], [], None
        for p in s.pop("inserts"):
            y = p.pop("y")
            if row is None:
                s.setdefault("unclassified_slots", []).append(p)
                s["slot_classification_complete"] = False
            elif abs(y - row) < 6:
                inst = p
            elif y < row:
                midi.append(p)
            else:
                # Each empty audio effect row above this plug-in occupies a physical slot.
                slot = (len(fx) + 1 + sum(empty_y < y - 6 for empty_y in empty_fx)
                        if s.get("insert_slots_complete", True) else None)
                fx.append({"slot": slot, **p})
        if s.get("slot_classification_complete") is False and unread_reference:
            s.setdefault("mixer_warnings", []).append("Could not read some Mixer input reference strip controls.")
        s["instrument"], s["midi_fx"], s["inserts"] = inst, midi, fx
    complete = len(got) == len(wanted) and not any(s.get("unread") for s in got.values())
    return [got.get(i, {"name": names[i], "unread": True}) for i in range(len(strips))], complete


def _pair(left: list[str | None], right: list[str | None], *, allow_renamed: bool = True) -> dict[int, int]:
    """Match track and mixer positions using unique names and the order between them."""
    left_counts, right_counts = Counter(left), Counter(right)
    right_unique = {name: j for j, name in enumerate(right) if name and right_counts[name] == 1}
    pairs = {i: right_unique[name] for i, name in enumerate(left)
             if name in right_unique and left_counts[name] == 1}
    if list(pairs.values()) != sorted(pairs.values()):
        return pairs  # Reordered anchors rule out any positional inference.

    bounds = [(-1, -1), *pairs.items(), (len(left), len(right))]
    for (a, b), (end_a, end_b) in zip(bounds, bounds[1:]):
        left_gap, right_gap = left[a + 1:end_a], right[b + 1:end_b]
        if allow_renamed and len(left_gap) == len(right_gap) and all(
            x and y and (x == y or (left_counts[x] == 1 and right_counts[y] == 1
                                  and x not in right_counts and y not in left_counts))
            for x, y in zip(left_gap, right_gap)
        ):
            pairs.update(zip(range(a + 1, end_a), range(b + 1, end_b)))
            continue

        # Extra strips are allowed. Shared names must have the same count and order
        # before occurrences of those names can be paired within this gap.
        shared = (set(left_gap) & set(right_gap)) - {None, ""}
        left_matches = [i for i in range(a + 1, end_a) if left[i] in shared]
        right_matches = [j for j in range(b + 1, end_b) if right[j] in shared]
        if [left[i] for i in left_matches] == [right[j] for j in right_matches]:
            pairs.update(zip(left_matches, right_matches))
    return pairs


def _has_ordered_region_end(region: dict) -> bool:
    start, end = region.get("start"), region.get("end")
    if start is None or end is None:
        return False
    return tuple(map(int, start.split("."))) <= tuple(map(int, end.split(".")))


def _saved_timing_complete(region: dict) -> bool:
    return region.get("start") is not None and (
        _has_ordered_region_end(region) or _positive_finite_number(region.get("length_seconds")) is not None
    )


def _stack_is_collapsed(item) -> bool:
    if item is None:
        return False
    values = [ax.attr(item, "AXDisclosing")]
    disclosure = ax.find(item, role_="AXDisclosureTriangle", max_depth=1)
    if disclosure is not None:
        values.extend((ax.attr(disclosure, "AXDisclosing"), ax.attr(disclosure, "AXExpanded"), ax.value(disclosure)))
    expanded = {L._truthy(value) for value in values} - {None}
    return expanded == {False}


def _beneath_collapsed_stack(track: dict, saved_tracks: dict[int, dict], collapsed: dict[int, bool]) -> bool:
    while track["depth"] > 0:
        parent = saved_tracks.get(track["parent"])
        if parent is None or parent["number"] >= track["number"] or parent["depth"] != track["depth"] - 1:
            return False
        if parent["number"] in collapsed:
            return collapsed[parent["number"]]
        track = parent
    return False


def take(root, pid: int) -> dict:
    started = time.time()
    win = L.main_window(root)
    area = L.tracks_area(win) if win is not None else None
    if area is None:
        raise RuntimeError("no arrangement window is open")
    warnings: list[str] = []
    heads = headers(win)
    if not heads:
        raise RuntimeError("Logic did not expose any track headers")
    live, unmapped, unread_lanes = read_regions(area, heads)
    unread_tracks = {number for number in unread_lanes or [] if number is not None}
    if unread_lanes is None:
        warnings.append("Could not read lanes from the arrangement canvas. Live region coverage is incomplete.")
    elif not unread_lanes and not any(live.values()) and not unmapped:
        warnings.append("No live regions found. The arrangement may be empty or inaccessible.")
    if unread_tracks:
        warnings.append(f"Could not read region lanes on tracks {sorted(unread_tracks)}.")
    if unread_lanes and None in unread_lanes:
        warnings.append("Could not read additional region lanes without matching track headers.")
    if unmapped:
        warnings.append(f"Could not match {len(unmapped)} populated region lanes to tracks. "
                        "Region counts may be incomplete.")
    unknown_timing = sorted(number for number, regions in live.items()
                            if not all(_has_ordered_region_end(region) for region in regions))
    if unknown_timing:
        warnings.append(f"Could not read region timing for some regions on tracks {unknown_timing}.")
    path, saved, saved_at = None, None, None
    try:
        path = project_data_path(win)
    except (OSError, ValueError, AttributeError, TypeError):
        warnings.append("Could not determine the saved project alternative")
    if path:
        import plistlib

        rate = None
        try:
            with open(os.path.join(os.path.dirname(path), "MetaData.plist"), "rb") as f:
                rate = plistlib.load(f).get("SampleRate")
        except (OSError, ValueError, AttributeError, TypeError):
            warnings.append("Could not read the saved project's sample-rate metadata.")
        try:
            saved = read_file(path, rate)
            saved_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(path)))
        except (OSError, ValueError, struct.error, AttributeError, TypeError, IndexError):
            warnings.append("Could not read saved project data")
    saved_tracks = {f["number"]: f for f in saved["tracks"]} if saved is not None else {}
    parents = {f["parent"] for f in saved_tracks.values()}
    collapsed = {h["number"]: _stack_is_collapsed(h.get("item")) for h in heads if h["number"] in parents}
    mixer, opened = _open_mixer(root, win)
    view = _view(mixer)
    try:
        strips, complete = read_mixer(root, pid, mixer, "Tracks")
        pair = _pair([h["name"] for h in heads], [s["name"] for s in strips])
        tracks = [{"number": h["number"], "name": h["name"], "state": h["state"], "hidden_in_stack": False,
                   "regions": live.get(h["number"], []),
                   "regions_complete": h["number"] in live and h["number"] not in unread_tracks
                   and h["number"] not in unknown_timing,
                   "strip": {"mixer_position": pair[i] + 1, **strips[pair[i]]} if i in pair else None}
                  for i, h in enumerate(heads)]
        for track in tracks:
            if unread_lanes is None:
                track["regions_warning"] = "Could not read lanes from the arrangement canvas."
            elif track["number"] in unread_tracks:
                track["regions_warning"] = "Could not read all region lanes on this track."
        live_numbers = {t["number"] for t in tracks}
        match = all(
            t["number"] in saved_tracks and saved_tracks[t["number"]]["name"] is not None and
            saved_tracks[t["number"]]["name"]
            in (t["name"], (t["strip"] or {}).get("name")) for t in tracks)
        hidden = []
        if match:
            unverified = []
            for number in sorted(saved_tracks.keys() - live_numbers):
                f = saved_tracks[number]
                if _beneath_collapsed_stack(f, saved_tracks, collapsed):
                    hidden.append(f)
                else:
                    unverified.append(number)
            if unverified:
                warnings.append(f"Omitted saved tracks {unverified} because their membership in a collapsed stack "
                                "could not be verified.")
        track_names = [strip["name"] for strip in strips]
        where: dict[int, int] = {}
        extra_positions: set[int] = set()
        views_match = False

        def positions(names):
            nonlocal views_match
            shared = _pair(track_names, names, allow_renamed=False)
            remaining = {name for i, name in enumerate(track_names) if i not in shared}
            views_match = not remaining
            if all(remaining):
                existing_positions = set(shared.values())
                extra_positions.update(j for j, name in enumerate(names) if j not in existing_positions
                                       and name not in remaining and (name or not remaining))
            if hidden:
                p = _pair([n for _, n in saved["mixer_order"]], names, allow_renamed=False)
                at = {oid: p.get(i) for i, (oid, _) in enumerate(saved["mixer_order"])}
                where.update({f["number"]: at[f["object_id"]] for f in hidden
                              if at.get(f["object_id"]) in extra_positions})
            return extra_positions

        all_strips, all_complete = [], False
        if view or opened:
            try:
                all_strips, all_complete = read_mixer(root, pid, mixer, "All", positions)
            except RuntimeError as e:
                warnings.append(f"Mixer All coverage is incomplete: {e}.")
                where.clear()
                extra_positions.clear()
            else:
                if not views_match:
                    warnings.append("Mixer All coverage is incomplete: some strips could not be matched across views.")
                if not all_complete:
                    warnings.append("Some Mixer All strips could not be read. They are marked unread.")
        else:
            warnings.append("Mixer All coverage is incomplete: the original Mixer view could not be determined.")
        if match:
            unknown_saved_timing = []
            for f in hidden:
                j = where.get(f["number"])
                saved_regions = f["regions"]
                timing_complete = all(_saved_timing_complete(region) for region in saved_regions)
                if not timing_complete:
                    unknown_saved_timing.append(f["number"])
                tracks.append({"number": f["number"], "name": f["name"], "state": "", "hidden_in_stack": True,
                               "regions": saved_regions, "regions_source": "last save",
                               "regions_complete": timing_complete,
                               "strip": {"mixer_position": j + 1, "mixer_view": "All", **all_strips[j]}
                               if j is not None else None})
            if unknown_saved_timing:
                warnings.append(f"Could not read saved region timing for some regions on tracks {unknown_saved_timing}.")
            tracks.sort(key=lambda t: t["number"])
            included_numbers = {t["number"] for t in tracks}
            unverified_parents = []
            for t in tracks:
                f = saved_tracks[t["number"]]
                if f["parent"] is not None and f["parent"] not in included_numbers:
                    unverified_parents.append(t["number"])
                    continue
                t["depth"], t["stack_parent"] = f["depth"], f["parent"]
            if unverified_parents:
                warnings.append(f"Could not verify saved stack parents for tracks {unverified_parents}.")
        else:
            warnings.append("the saved track list differs from the live one (or is unreadable), so stack "
                            "parents and tracks in collapsed stacks are omitted; save and run again")
    finally:
        if view:
            _view(mixer, view)
        if opened:
            ax.press(ax.attr(mixer, "AXCloseButton"))
    if not complete:
        warnings.append("Some Mixer Tracks strips could not be read. They are marked unread.")
    missing = [t["number"] for t in tracks if t["strip"] is None and not t["hidden_in_stack"]]
    if missing:
        warnings.append(f"no mixer strip matched for tracks {missing}")
    hidden_unmatched = [t["number"] for t in tracks if t["strip"] is None and t["hidden_in_stack"]]
    if hidden_unmatched:
        warnings.append(f"Could not verify Mixer All strip matches for hidden tracks {hidden_unmatched}.")
    renamed = [t["number"] for t in tracks if t["strip"] and t["strip"].get("name") != t["name"]]
    used = set(pair.values())
    other_strips = [{"mixer_position": j + 1, "mixer_view": "Tracks", **s}
                    for j, s in enumerate(strips) if j not in used]
    hidden_positions = set(where.values())
    other_strips.extend({"mixer_position": j + 1, "mixer_view": "All", **all_strips[j]}
                        for j in sorted(extra_positions - hidden_positions))
    published_strips = other_strips + [t["strip"] for t in tracks if t["strip"] is not None]
    warnings.extend(sorted({warning for s in published_strips for warning in s.get("mixer_warnings", [])}))
    uncalibrated_views = {s.get("mixer_view", "Tracks") for s in published_strips
                          if s.get("slot_classification_complete") is False}
    for view_name in sorted(uncalibrated_views):
        warnings.append(f"Mixer {view_name} slot classification is incomplete because the input row could not be read.")
    if any(s.get("insert_slots_complete") is False for s in published_strips):
        warnings.append("Some mixer insert indices are unknown because slot positions could not be verified.")
    if any(s.get("send_slots_complete") is False for s in published_strips):
        warnings.append("Some mixer send indices are unknown because slot positions could not be verified.")
    incomplete_strips = [s for s in published_strips if s.get("sends_complete") is False or s.get("unread_controls")]
    if incomplete_strips:
        warnings.append(f"Some mixer sends, slots, or control states have incomplete readback on "
                        f"{len(incomplete_strips)} strips.")
        control_names = sorted({name for s in incomplete_strips for name in s.get("unread_controls", [])})
        if control_names:
            warnings.append(f"Unreadable Mixer control states: {', '.join(control_names)}.")
    return {"project": str(ax.title(win)), "taken_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "seconds": round(time.time() - started, 1), "project_last_saved": saved_at,
            "stack_parents": "from the last save; visible track numbers and names agree" if match else None,
            "hidden_tracks": [t["number"] for t in tracks if t["hidden_in_stack"]],
            "strip_name_differs": renamed, "warnings": warnings, "tracks": tracks,
            "unmapped_region_lanes": unmapped,
            "other_strips": other_strips, "other_strips_complete": complete and all_complete and views_match}
