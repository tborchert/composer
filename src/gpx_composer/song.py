"""The Song model: a thin, lossless wrapper around a Guitar Pro 6 score.

The GPIF XML stays the source of truth, so everything this library does not
understand (sound settings, effects, layout, ...) survives a round trip.

Numbering convention for everything public: **1-based** bars, tracks,
staves, voices and strings (string 1 = highest-pitched string, as in tab).

GPIF structure (all cross references are by id):

    MasterBars/MasterBar   one per bar: time signature, key, section, and
                           <Bars>: one Bar id per *staff* of every track
    Bars/Bar               clef + <Voices>: 4 Voice ids (-1 = unused)
    Voices/Voice           <Beats>: Beat ids in order
    Beats/Beat             <Rhythm ref>, <Notes> ids (absent = rest)
    Notes/Note             String/Fret, Octave/Tone or Element/Variation
    Rhythms/Rhythm         NoteValue, dots, tuplet

Guitar Pro de-duplicates identical bars/voices/beats/notes, so elements are
shared. Every edit here is copy-on-write: shared elements are cloned before
they are modified, and unreachable ones are dropped on save.
"""

from __future__ import annotations

import copy
import functools
import re
import struct
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Iterable

from lxml import etree

from . import music
from .container import read_gpx, write_gpx

_PARSER = etree.XMLParser(strip_cdata=False, huge_tree=True, resolve_entities=False)
_KINDS = ("Bar", "Voice", "Beat", "Note", "Rhythm")
MAX_FRET = 24
DYNAMICS = ["PPP", "PP", "P", "MP", "MF", "F", "FF", "FFF"]
_WHAMMY_PROPS = ("WhammyBarDestinationValue", "WhammyBarMiddleValue", "WhammyBarOriginValue")


@dataclass
class Track:
    index: int  # 1-based position in the score
    id: str
    name: str
    short_name: str
    instrument: str  # GP6 instrument ref, e.g. "s-gtr6", "e-bass4", "drmkt"
    kind: str  # "stringed" | "drums" | "pitched"
    tuning: list[int] = field(default_factory=list)  # MIDI, lowest string first
    capo: int = 0
    staves: int = 1
    midi_program: int | None = None
    midi_channel: int | None = None

    def tuning_names(self) -> list[str]:
        return [music.pitch_name(p) for p in self.tuning]

    def describe(self) -> str:
        bits = [f"{self.index}. {self.name}", f"[{self.kind}, {self.instrument}"]
        if self.kind == "stringed":
            bits[-1] += f", {len(self.tuning)} strings, tuning {' '.join(self.tuning_names())}"
            if self.capo:
                bits[-1] += f", capo {self.capo}"
        if self.staves > 1:
            bits[-1] += f", {self.staves} staves"
        bits[-1] += "]"
        return " ".join(bits)


def _cdata(text: str) -> etree.CDATA:
    return etree.CDATA(text)


def _text(el: etree._Element | None, path: str | None = None, default: str = "") -> str:
    if el is None:
        return default
    node = el.find(path) if path else el
    if node is None or node.text is None:
        return default
    return node.text.strip()


def _ids(text: str | None) -> list[str]:
    return text.split() if text else []


def parse_ranges(spec: str | int | Iterable, limit: int | None = None) -> list[int]:
    """'1-4,9,12-10' -> [1,2,3,4,9,12,11,10]. Order and repeats are kept."""
    if isinstance(spec, int):
        return [spec]
    if not isinstance(spec, str):
        out: list[int] = []
        for item in spec:
            out.extend(parse_ranges(item, limit))
        return out
    out = []
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError(f"bad range {part!r} (expected e.g. 1-8,17,20-24)")
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        step = 1 if b >= a else -1
        out.extend(range(a, b + step, step))
    if limit is not None:
        bad = [n for n in out if not 1 <= n <= limit]
        if bad:
            raise ValueError(f"out of range (1-{limit}): {bad[:5]}")
    return out


UNDO_LIMIT = 50


def _describe_call(name: str, args: tuple, kwargs: dict) -> str:
    def short(v) -> str:
        r = repr(v)
        return r if len(r) <= 60 else r[:57] + "..."

    parts = [short(a) for a in args] + [f"{k}={short(v)}" for k, v in kwargs.items()]
    return f"{name}({', '.join(parts)})"


def _edit(method):
    """Mark a Song method as an edit: it is logged, undoable, and atomic
    (if it raises, the song is left exactly as it was)."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if self._edit_depth:  # an edit calling another edit counts once
            return method(self, *args, **kwargs)
        snap = self._snapshot()
        self._edit_depth += 1
        try:
            result = method(self, *args, **kwargs)
        except BaseException:
            self._restore(snap)
            raise
        finally:
            self._edit_depth -= 1
        desc = _describe_call(method.__name__, args, kwargs)
        self._undo.append((desc, snap))
        del self._undo[:-UNDO_LIMIT]
        self.log.append(desc)
        return result

    return wrapper


class Song:
    """A Guitar Pro 6 score loaded from a .gpx file."""

    def __init__(self, files: dict[str, bytes], source: str | None = None):
        if "score.gpif" not in files:
            raise ValueError("container has no score.gpif")
        self.files = dict(files)
        self.source = source
        self.root = etree.fromstring(files["score.gpif"], _PARSER)
        self.warnings: list[str] = []
        self.log: list[str] = []  # edits made in this session, oldest first
        self._undo: list[tuple[str, tuple]] = []
        self._edit_depth = 0
        self._saved_upto = 0
        self._reindex()

    # ------------------------------------------------------------ undo

    def _snapshot(self) -> tuple:
        return self._xml_bytes(), dict(self.files), list(self.warnings)

    def _restore(self, snap: tuple) -> None:
        xml, files, warnings = snap
        self.files = dict(files)
        self.root = etree.fromstring(xml, _PARSER)
        self.warnings = list(warnings)
        self._reindex()

    def undo(self, steps: int = 1) -> list[str]:
        """Undo the last `steps` edits (up to the last 50); returns what was undone."""
        undone = []
        for _ in range(steps):
            if not self._undo:
                break
            desc, snap = self._undo.pop()
            self._restore(snap)
            self.log.pop()
            undone.append(desc)
        self._saved_upto = min(self._saved_upto, len(self.log))
        return undone

    @property
    def can_undo(self) -> int:
        """How many edits can currently be undone."""
        return len(self._undo)

    # ------------------------------------------------------------ loading

    @classmethod
    def load(cls, path: str | Path) -> "Song":
        """Load a .gpx file, a bare score.gpif, or a workspace directory."""
        path = Path(path)
        if path.is_dir():
            from .workspace import Workspace

            return Workspace(path).song()
        data = path.read_bytes()
        if data.lstrip()[:5] == b"<?xml" or data.lstrip()[:5] == b"<GPIF":
            return cls({"score.gpif": data}, str(path))
        return cls(read_gpx(data), str(path))

    def save(self, path: str | Path, compress: bool = True) -> Path:
        """Write a .gpx file (or a bare score.gpif if path ends in .gpif).

        In a working session, edit a Workspace instead and build the .gpx
        once at the end (see gpx_composer.workspace).
        """
        self._compact()
        xml = self._xml_bytes()
        self.files["score.gpif"] = xml
        path = Path(path)
        if path.suffix.lower() == ".gpif":
            path.write_bytes(xml)
        else:
            path.write_bytes(write_gpx(self.files, compress=compress))
        return path

    def copy(self) -> "Song":
        files = dict(self.files)
        files["score.gpif"] = self._xml_bytes()
        return Song(files, self.source)

    def _xml_bytes(self) -> bytes:
        return b'<?xml version="1.0" encoding="utf-8"?>\n' + etree.tostring(self.root, encoding="utf-8", xml_declaration=False)

    def _reindex(self) -> None:
        self._els: dict[str, dict[str, etree._Element]] = {}
        self._next: dict[str, int] = {}
        for kind in _KINDS:
            box = self._box(kind)
            items = {el.get("id"): el for el in box.findall(kind)}
            self._els[kind] = items
            self._next[kind] = max((int(i) for i in items if i.lstrip("-").isdigit()), default=-1) + 1
        self._rhythm_cache: dict[tuple, str] = {}
        for rid, el in self._els["Rhythm"].items():
            self._rhythm_cache.setdefault(self._rhythm_key(el), rid)

    def _box(self, kind: str) -> etree._Element:
        box = self.root.find(kind + "s")
        if box is None:
            box = etree.SubElement(self.root, kind + "s")
        return box

    def _new_id(self, kind: str) -> str:
        n = self._next[kind]
        self._next[kind] = n + 1
        return str(n)

    def _add(self, kind: str, el: etree._Element) -> str:
        nid = self._new_id(kind)
        el.set("id", nid)
        el.tail = "\n"
        self._box(kind).append(el)
        self._els[kind][nid] = el
        return nid

    # ------------------------------------------------------- score metadata

    def _score_field(self, name: str) -> str:
        return _text(self.root.find("Score"), name)

    def _set_score_field(self, name: str, value: str) -> None:
        score = self.root.find("Score")
        el = score.find(name)
        if el is None:
            el = etree.SubElement(score, name)
        el.text = _cdata(value)

    @property
    def title(self) -> str:
        return self._score_field("Title")

    @title.setter
    @_edit
    def title(self, value: str) -> None:
        self._set_score_field("Title", value)

    @property
    def artist(self) -> str:
        return self._score_field("Artist")

    @artist.setter
    @_edit
    def artist(self, value: str) -> None:
        self._set_score_field("Artist", value)

    @property
    def album(self) -> str:
        return self._score_field("Album")

    def metadata(self) -> dict[str, str]:
        score = self.root.find("Score")
        keys = ["Title", "SubTitle", "Artist", "Album", "Words", "Music", "WordsAndMusic", "Copyright", "Tabber", "Instructions", "Notices"]
        return {k: _text(score, k) for k in keys if _text(score, k)}

    # --------------------------------------------------------------- tracks

    def _track_elements(self) -> list[etree._Element]:
        by_id = {t.get("id"): t for t in self.root.findall("Tracks/Track")}
        order = _ids(_text(self.root, "MasterTrack/Tracks")) or list(by_id)
        return [by_id[i] for i in order if i in by_id]

    @property
    def tracks(self) -> list[Track]:
        out = []
        for i, el in enumerate(self._track_elements(), start=1):
            props = {p.get("name"): p for p in el.findall("Properties/Property")}
            tuning = [int(x) for x in _text(props.get("Tuning"), "Pitches").split()] if "Tuning" in props else []
            capo = int(_text(props.get("CapoFret"), "Fret", "0") or 0) if "CapoFret" in props else 0
            instrument = el.find("Instrument").get("ref", "") if el.find("Instrument") is not None else ""
            gm = el.find("GeneralMidi")
            if tuning:
                kind = "stringed"
            elif gm is not None and gm.get("table") == "Percussion" or instrument in ("drmkt", "shkr", "perc"):
                kind = "drums"
            else:
                kind = "pitched"
            program = _text(gm, "Program") if gm is not None else ""
            channel = _text(gm, "PrimaryChannel") if gm is not None else ""
            out.append(
                Track(
                    index=i,
                    id=el.get("id"),
                    name=_text(el, "Name"),
                    short_name=_text(el, "ShortName"),
                    instrument=instrument,
                    kind=kind,
                    tuning=tuning,
                    capo=capo,
                    staves=2 if instrument.endswith("-gs") else 1,
                    midi_program=int(program) if program.isdigit() else None,
                    midi_channel=int(channel) if channel.isdigit() else None,
                )
            )
        if out and self.master_bars:
            want = sum(t.staves for t in out)
            have = len(_ids(_text(self.master_bars[0], "Bars")))
            if have != want and not getattr(self, "_warned_slots", False):
                self._warned_slots = True
                self.warnings.append(f"bar slots ({have}) do not match staves ({want}); staff mapping may be off")
        return out

    def track(self, ref: int | str | Track) -> Track:
        """Find a track by 1-based number or (part of) its name."""
        tracks = self.tracks
        if isinstance(ref, Track):
            return tracks[ref.index - 1]
        if isinstance(ref, str) and ref.isdigit():
            ref = int(ref)
        if isinstance(ref, int):
            if not 1 <= ref <= len(tracks):
                raise IndexError(f"track {ref} out of range 1-{len(tracks)}")
            return tracks[ref - 1]
        exact = [t for t in tracks if t.name.lower() == ref.lower()]
        partial = [t for t in tracks if ref.lower() in t.name.lower()]
        hits = exact or partial
        if len(hits) != 1:
            raise KeyError(f"track {ref!r} matches {len(hits)} tracks: {[t.name for t in tracks]}")
        return hits[0]

    def _track_el(self, track: Track) -> etree._Element:
        return self._track_elements()[track.index - 1]

    def _slots(self, track: Track) -> list[int]:
        """Positions in MasterBar/Bars belonging to a track (one per staff)."""
        start = sum(t.staves for t in self.tracks[: track.index - 1])
        return list(range(start, start + track.staves))

    def lyrics(self, track: int | str = 1) -> str:
        el = self._track_el(self.track(track))
        lines = [_text(line, "Text") for line in el.findall("Lyrics/Line")]
        return "\n".join(line for line in lines if line)

    # ---------------------------------------------------------- master bars

    @property
    def master_bars(self) -> list[etree._Element]:
        return self.root.findall("MasterBars/MasterBar")

    @property
    def bar_count(self) -> int:
        return len(self.master_bars)

    def time_signature(self, bar: int) -> tuple[int, int]:
        num, den = _text(self.master_bars[bar - 1], "Time", "4/4").split("/")
        return int(num), int(den)

    def bar_ticks(self, bar: int) -> int:
        num, den = self.time_signature(bar)
        return num * 3840 // den

    def key_signature(self, bar: int = 1) -> tuple[int, str]:
        key = self.master_bars[bar - 1].find("Key")
        return int(_text(key, "AccidentalCount", "0") or 0), _text(key, "Mode", "Major")

    def uses_flats(self, bar: int = 1) -> bool:
        return self.key_signature(bar)[0] < 0

    def bar_markers(self, bar: int) -> dict:
        """Repeat signs, alternate endings, directions etc. of one bar."""
        mb = self.master_bars[bar - 1]
        out: dict = {}
        rep = mb.find("Repeat")
        if rep is not None:
            if rep.get("start") == "true":
                out["repeat_start"] = True
            if rep.get("end") == "true":
                out["repeat_end"] = int(rep.get("count", "2") or 2)
        if _text(mb, "AlternateEndings"):
            out["alternate_endings"] = _text(mb, "AlternateEndings")
        directions = mb.find("Directions")
        if directions is not None:
            out["directions"] = [f"{d.tag}:{_text(d)}" for d in directions]
        if mb.find("DoubleBar") is not None:
            out["double_bar"] = True
        if mb.find("Fermatas") is not None:
            out["fermata"] = True
        if _text(mb, "TripletFeel"):
            out["triplet_feel"] = _text(mb, "TripletFeel")
        return out

    def sections(self) -> list[dict]:
        """Rehearsal sections: number, letter, text, first and last bar."""
        out = []
        for i, mb in enumerate(self.master_bars, start=1):
            sec = mb.find("Section")
            if sec is not None:
                out.append({"section": len(out) + 1, "letter": _text(sec, "Letter"), "text": _text(sec, "Text"), "start": i})
        for k, s in enumerate(out):
            s["end"] = out[k + 1]["start"] - 1 if k + 1 < len(out) else self.bar_count
        return out

    def section_of(self, bar: int) -> dict | None:
        found = None
        for s in self.sections():
            if s["start"] <= bar:
                found = s
        return found

    def section_bars(self, *numbers: int | str) -> list[int]:
        """Bars of the given section numbers (see sections()), in order."""
        secs = self.sections()
        out: list[int] = []
        for n in numbers:
            for k in parse_ranges(n) if isinstance(n, str) else [n]:
                s = secs[k - 1]
                out.extend(range(s["start"], s["end"] + 1))
        return out

    def tempo_map(self) -> list[dict]:
        out = []
        for a in self.root.findall("MasterTrack/Automations/Automation"):
            if _text(a, "Type") == "Tempo":
                value = _text(a, "Value").split()
                out.append({"bar": int(_text(a, "Bar", "0")) + 1, "position": float(_text(a, "Position", "0")), "bpm": float(value[0]), "linear": _text(a, "Linear") == "true"})
        return sorted(out, key=lambda t: (t["bar"], t["position"]))

    def tempo_at(self, bar: int) -> float:
        bpm = 120.0
        for t in self.tempo_map():
            if t["bar"] <= bar:
                bpm = t["bpm"]
        return bpm

    def duration_seconds(self) -> float:
        """Approximate length, ignoring repeats and mid-bar tempo changes."""
        return sum(self.bar_ticks(b) / 960 * 60 / self.tempo_at(b) for b in range(1, self.bar_count + 1))

    # ---------------------------------------------------- reading the music

    def _rhythm_key(self, el: etree._Element) -> tuple:
        dot = el.find("AugmentationDot")
        tup = el.find("PrimaryTuplet")
        return (
            _text(el, "NoteValue", "Quarter"),
            int(dot.get("count", "0")) if dot is not None else 0,
            (int(tup.get("num")), int(tup.get("den"))) if tup is not None else None,
        )

    def _bar_id(self, track: Track, bar: int, staff: int = 1) -> str:
        slots = _ids(_text(self.master_bars[bar - 1], "Bars"))
        return slots[self._slots(track)[staff - 1]]

    def _note_info(self, note: etree._Element, track: Track, flats: bool) -> dict:
        props = {p.get("name"): p for p in note.findall("Properties/Property")}
        info: dict = {}

        def num(prop: str, child: str) -> int | None:
            p = props.get(prop)
            return int(_text(p, child)) if p is not None and _text(p, child).lstrip("-").isdigit() else None

        fret, string = num("Fret", "Fret"), num("String", "String")
        element, variation = num("Element", "Element"), num("Variation", "Variation")
        octave, tone, midi = num("Octave", "Number"), num("Tone", "Step"), num("Midi", "Number")
        pitch = None
        if fret is not None and string is not None and track.tuning:
            pitch = track.tuning[string] + track.capo + fret
            info["string"] = len(track.tuning) - string
            info["fret"] = fret
        elif element is not None or (track.kind == "drums" and octave is None and midi is None):
            info["drum"] = music.drum_name(element, variation, track.instrument)
            gm = music.drum_midi(element, variation, track.instrument)
            if gm is not None:
                info["gm"] = gm
        elif octave is not None:
            pitch = octave * 12 + (tone or 0)
        elif midi is not None:
            pitch = midi
        if pitch is not None:
            info["pitch"] = pitch
            acc = _text(note, "Accidental")
            info["name"] = music.pitch_name(pitch, flats=acc == "Flat" or (flats and acc != "Sharp"))
        tie = note.find("Tie")
        if tie is not None:
            if tie.get("origin") == "true":
                info["tie_origin"] = True
            if tie.get("destination") == "true":
                info["tie_dest"] = True
        flags = []
        accent = int(_text(note, "Accent", "0") or 0)
        if accent & 1:
            flags.append("stac")
        if accent & 4:
            flags.append("hacc")
        if accent & 8:
            flags.append("acc")
        if note.find("AntiAccent") is not None:
            flags.append("ghost")
        if note.find("LetRing") is not None:
            flags.append("lr")
        if note.find("Vibrato") is not None:
            flags.append("vib")
        for prop, flag in (("PalmMuted", "pm"), ("Muted", "x"), ("HopoOrigin", "h"), ("HopoDestination", "hd"), ("Slide", "sl"), ("Bended", "bend"), ("HarmonicType", "harm"), ("Tapped", "tap")):
            if prop in props:
                flags.append(flag)
        if flags:
            info["flags"] = flags
        return info

    def _chord_names(self, track_el: etree._Element) -> dict[str, str]:
        items = track_el.findall("Properties/Property[@name='DiagramCollection']/Items/Item")
        return {it.get("id"): it.get("name", "") for it in items}

    def bar_content(self, track: int | str | Track, bar: int) -> list[list[list[dict]]]:
        """[staff][voice] -> list of beat dicts (start/ticks in 960-per-quarter ticks)."""
        tr = self.track(track)
        flats = self.uses_flats(bar)
        chords = self._chord_names(self._track_el(tr))
        staves = []
        for staff in range(1, tr.staves + 1):
            bar_el = self._els["Bar"].get(self._bar_id(tr, bar, staff))
            voices = []
            for vid in _ids(_text(bar_el, "Voices")) if bar_el is not None else []:
                if vid == "-1" or vid not in self._els["Voice"]:
                    voices.append([])
                    continue
                beats, pos = [], Fraction(0)
                for bid in _ids(_text(self._els["Voice"][vid], "Beats")):
                    beat = self._els["Beat"][bid]
                    rh = self._rhythm_key(self._els["Rhythm"][beat.find("Rhythm").get("ref")])
                    grace = beat.find("GraceNotes") is not None
                    ticks = Fraction(0) if grace else music.rhythm_ticks(*rh)
                    notes = [self._note_info(self._els["Note"][n], tr, flats) for n in _ids(_text(beat, "Notes")) if n in self._els["Note"]]
                    info = {"start": pos, "ticks": ticks, "dur": music.rhythm_code(*rh), "rest": not notes, "notes": notes, "dynamic": _text(beat, "Dynamic", "MF")}
                    if grace:
                        info["grace"] = True
                    chord = _text(beat, "Chord")
                    if chord and chords.get(chord):
                        info["chord"] = chords[chord]
                    lyric = " ".join(_text(line) for line in beat.findall("Lyrics/Line") if _text(line))
                    if lyric:
                        info["lyric"] = lyric
                    if _text(beat, "FreeText"):
                        info["text"] = _text(beat, "FreeText")
                    beats.append(info)
                    pos += ticks
                voices.append(beats)
            while voices and not voices[-1]:
                voices.pop()
            staves.append(voices)
        return staves

    def iter_notes(self, track: int | str | Track, bars: Iterable[int] | None = None):
        """Yield (bar, staff, voice, beat_dict, note_dict) for every note."""
        tr = self.track(track)
        for bar in bars or range(1, self.bar_count + 1):
            for s, voices in enumerate(self.bar_content(tr, bar), start=1):
                for v, beats in enumerate(voices, start=1):
                    for beat in beats:
                        for note in beat["notes"]:
                            yield bar, s, v, beat, note

    def bar_is_empty(self, track: int | str | Track, bar: int) -> bool:
        return not any(b["notes"] for voices in self.bar_content(track, bar) for beats in voices for b in beats)

    # ------------------------------------------------------------- analysis

    def track_stats(self, track: int | str | Track) -> dict:
        tr = self.track(track)
        pitches: Counter = Counter()
        drums: Counter = Counter()
        flags: Counter = Counter()
        chords: Counter = Counter()
        positions: Counter = Counter()
        bars_with_notes = []
        n_notes = 0
        for bar in range(1, self.bar_count + 1):
            had = False
            for voices in self.bar_content(tr, bar):
                for beats in voices:
                    for beat in beats:
                        if beat.get("chord"):
                            chords[beat["chord"]] += 1
                        for note in beat["notes"]:
                            had = True
                            if note.get("tie_dest"):
                                continue
                            n_notes += 1
                            if "pitch" in note:
                                pitches[note["pitch"]] += 1
                            if "drum" in note:
                                drums[note["drum"]] += 1
                            if "fret" in note:
                                positions[note["fret"]] += 1
                            for f in note.get("flags", []):
                                flags[f] += 1
            if had:
                bars_with_notes.append(bar)
        out = {"track": tr.index, "name": tr.name, "kind": tr.kind, "notes": n_notes, "bars_with_notes": len(bars_with_notes), "active_bars": _compress_ranges(bars_with_notes)}
        if pitches:
            lo, hi = min(pitches), max(pitches)
            fl = self.uses_flats()
            out["range"] = f"{music.pitch_name(lo, fl)} - {music.pitch_name(hi, fl)}"
            out["top_pitches"] = [f"{music.pitch_name(p, fl)}x{c}" for p, c in pitches.most_common(8)]
            pcs: Counter = Counter()
            for p, c in pitches.items():
                pcs[p % 12] += c
            out["key_guess"] = music.guess_key(pcs)
        if positions:
            out["fret_range"] = f"{min(positions)}-{max(positions)}"
        if drums:
            out["drums"] = dict(drums.most_common())
        if chords:
            out["chord_diagrams"] = dict(chords.most_common())
        if flags:
            out["techniques"] = dict(flags.most_common())
        return out

    def pitch_class_weights(self, bars: Iterable[int] | None = None, tracks: Iterable | None = None) -> Counter:
        weights: Counter = Counter()
        trs = [self.track(t) for t in tracks] if tracks else [t for t in self.tracks if t.kind != "drums"]
        for tr in trs:
            for _, _, _, beat, note in self.iter_notes(tr, bars):
                if "pitch" in note:
                    weights[note["pitch"] % 12] += float(beat["ticks"]) or 1
        return weights

    def harmony(self, bars: Iterable[int] | None = None, tracks: Iterable | None = None, per: str = "beat") -> list[dict]:
        """Guess the chord sounding in each segment of each bar.

        per: "beat" (each time-signature beat), "half" or "bar".
        Uses every pitched track unless `tracks` is given. Heuristic.
        """
        trs = [self.track(t) for t in tracks] if tracks else [t for t in self.tracks if t.kind != "drums"]
        out = []
        for bar in bars or range(1, self.bar_count + 1):
            length = self.bar_ticks(bar)
            num, den = self.time_signature(bar)
            nseg = {"beat": num, "half": 2, "bar": 1}[per]
            seg = Fraction(length, nseg)
            weights = [Counter() for _ in range(nseg)]
            lowest: list[int | None] = [None] * nseg
            for tr in trs:
                for voices in self.bar_content(tr, bar):
                    for beats in voices:
                        for beat in beats:
                            a, b = beat["start"], beat["start"] + beat["ticks"]
                            for note in beat["notes"]:
                                if "pitch" not in note:
                                    continue
                                for k in range(nseg):
                                    ov = min(b, seg * (k + 1)) - max(a, seg * k)
                                    if ov > 0:
                                        weights[k][note["pitch"] % 12] += float(ov)
                                        if lowest[k] is None or note["pitch"] < lowest[k]:
                                            lowest[k] = note["pitch"]
            flats = self.uses_flats(bar)
            out.append({"bar": bar, "chords": [music.guess_chord(w, lowest[k], flats) for k, w in enumerate(weights)]})
        return out

    # ---------------------------------------------------------- formatting

    def format_beat(self, beat: dict, show_dynamic: bool = False) -> str:
        if beat["rest"]:
            body = "r"
        else:
            body = ",".join(_fmt_note(n) for n in beat["notes"])
        s = ("g" if beat.get("grace") else "") + beat["dur"] + ":" + body
        if beat.get("chord"):
            s += f"[{beat['chord']}]"
        if beat.get("lyric"):
            s += '"' + beat["lyric"].replace('"', "'") + '"'
        if show_dynamic:
            s += "!" + beat["dynamic"].lower()
        return s

    def format_bar(self, track: int | str | Track, bar: int, _last_dyn: dict | None = None) -> list[str]:
        """Lines of compact notation for one bar of one track."""
        tr = self.track(track)
        staves = self.bar_content(tr, bar)
        lines = []
        last = _last_dyn if _last_dyn is not None else {}
        for s, voices in enumerate(staves, start=1):
            for v, beats in enumerate(voices, start=1):
                if not beats:
                    continue
                if all(b["rest"] for b in beats) and v > 1:
                    continue
                toks = []
                for b in beats:
                    show = not b["rest"] and last.get((s, v)) != b["dynamic"]
                    if show:
                        last[(s, v)] = b["dynamic"]
                    toks.append(self.format_beat(b, show_dynamic=show))
                label = f"s{s}v{v}" if tr.staves > 1 else f"v{v}"
                lines.append(f"{label}: " + " ".join(toks))
        return lines

    def bar_header(self, bar: int) -> str:
        num, den = self.time_signature(bar)
        bits = [f"bar {bar}", f"{num}/{den}"]
        mb = self.master_bars[bar - 1]
        sec = mb.find("Section")
        if sec is not None:
            bits.append(f"[{_text(sec, 'Text') or _text(sec, 'Letter')}]")
        for t in self.tempo_map():
            if t["bar"] == bar:
                bits.append(f"tempo={t['bpm']:g}")
        if bar == 1 or mb.find("Key") is not None and bar > 1 and self.key_signature(bar) != self.key_signature(bar - 1):
            bits.append("key=" + music.key_signature_name(*self.key_signature(bar)))
        if bar > 1 and self.time_signature(bar) != self.time_signature(bar - 1):
            bits.append("(time change)")
        markers = self.bar_markers(bar)
        if markers.get("repeat_start"):
            bits.append("|:")
        if "repeat_end" in markers:
            bits.append(f":| x{markers['repeat_end']}")
        if "alternate_endings" in markers:
            bits.append(f"ending {markers['alternate_endings']}")
        for d in markers.get("directions", []):
            bits.append(d)
        return "  ".join(bits)

    def format_track(self, track: int | str | Track, bars: Iterable[int] | None = None, skip_empty: bool = True) -> str:
        tr = self.track(track)
        lines = [f"# Track {tr.describe()}"]
        if tr.kind == "stringed":
            lines.append("# notes are PITCH@STRING/FRET (sounding pitch; string 1 = highest; fret relative to capo)")
        lines.append("# beat = DURATION:NOTES  (1 2 4 8 16 32 = whole..32nd, '.' dot, t3 triplet, g = grace; r = rest)")
        lines.append("# note marks: ~X tied from previous, X~ ties into next, {flags}; [Chord] \"lyric\" !dynamic")
        last: dict = {}
        empty_run: list[int] = []

        def flush():
            if empty_run:
                rng = f"{empty_run[0]}" if len(empty_run) == 1 else f"{empty_run[0]}-{empty_run[-1]}"
                lines.append(f"bars {rng}: (empty)" if len(empty_run) > 1 else f"bar {rng}: (empty)")
                empty_run.clear()

        for bar in bars or range(1, self.bar_count + 1):
            body = self.format_bar(tr, bar, last)
            if not body and skip_empty:
                empty_run.append(bar)
                continue
            flush()
            lines.append(self.bar_header(bar))
            lines.extend("  " + b for b in body or ["(empty)"])
        flush()
        return "\n".join(lines)

    def summary(self) -> str:
        meta = self.metadata()
        lines = [f"# {meta.get('Title', '(untitled)')}"]
        for k, v in meta.items():
            if k != "Title":
                lines.append(f"- {k}: {v}")
        secs = int(self.duration_seconds())
        acc, mode = self.key_signature(1)
        lines.append(f"- Bars: {self.bar_count}, approx. {secs // 60}:{secs % 60:02d} without repeats")
        lines.append(f"- Key signature: {music.key_signature_name(acc, mode)} (estimated from notes: {music.guess_key(self.pitch_class_weights())})")
        sigs = Counter(_text(mb, "Time") for mb in self.master_bars)
        lines.append("- Time signatures: " + ", ".join(f"{k} ({v} bars)" for k, v in sigs.most_common()))
        tempos = ", ".join(f"{t['bpm']:g} bpm @ bar {t['bar']}" for t in self.tempo_map())
        lines.append(f"- Tempo: {tempos or 'not set'}")
        repeats = [b for b in range(1, self.bar_count + 1) if self.bar_markers(b)]
        if repeats:
            lines.append("- Bars with repeats/directions: " + _compress_ranges(repeats))
        lines.append("\n## Tracks")
        for tr in self.tracks:
            st = self.track_stats(tr)
            extra = f"{st['notes']} notes, active bars {st['active_bars'] or '-'}"
            if "range" in st:
                extra += f", range {st['range']}"
            lines.append(f"- {tr.describe()} — {extra}")
        lines.append("\n## Sections")
        for s in self.sections():
            lines.append(f"- S{s['section']}: bars {s['start']}-{s['end']}  {s['text'] or s['letter']}")
        if not self.sections():
            lines.append("- (no section markers)")
        for w in self.warnings:
            lines.append(f"\nWARNING: {w}")
        return "\n".join(lines)

    def to_dict(self, tracks: Iterable | None = None, bars: Iterable[int] | None = None) -> dict:
        """Plain-JSON structure of the whole score (durations in quarter notes)."""
        bar_list = list(bars or range(1, self.bar_count + 1))
        trs = [self.track(t) for t in tracks] if tracks else self.tracks
        doc = {
            "metadata": self.metadata(),
            "bar_count": self.bar_count,
            "tempo": self.tempo_map(),
            "sections": self.sections(),
            "bars": [
                {"bar": b, "time": "/".join(map(str, self.time_signature(b))), "key": music.key_signature_name(*self.key_signature(b)), **self.bar_markers(b)}
                for b in bar_list
            ],
            "tracks": [],
        }
        for tr in trs:
            tdoc = {"track": tr.index, "name": tr.name, "kind": tr.kind, "instrument": tr.instrument, "staves": tr.staves}
            if tr.kind == "stringed":
                tdoc["tuning"] = tr.tuning_names()
                tdoc["capo"] = tr.capo
            tdoc["bars"] = []
            for b in bar_list:
                staves = []
                for s, voices in enumerate(self.bar_content(tr, b), start=1):
                    vs = []
                    for v, beats in enumerate(voices, start=1):
                        if not beats or all(x["rest"] for x in beats):
                            continue
                        vs.append({"voice": v, "beats": [_beat_json(x) for x in beats]})
                    if vs:
                        staves.append({"staff": s, "voices": vs})
                if staves:
                    tdoc["bars"].append({"bar": b, "staves": staves})
            doc["tracks"].append(tdoc)
        return doc

    # ================================================================ edits

    def _clone(self, kind: str, old_id: str, memo: dict) -> str:
        key = (kind, old_id)
        if key in memo:
            return memo[key]
        el = copy.deepcopy(self._els[kind][old_id])
        new_id = self._add(kind, el)
        memo[key] = new_id
        child = {"Bar": ("Voices", "Voice"), "Voice": ("Beats", "Beat"), "Beat": ("Notes", "Note")}.get(kind)
        if child:
            tag, ckind = child
            node = el.find(tag)
            if node is not None and node.text:
                node.text = " ".join(i if i == "-1" or i not in self._els[ckind] else self._clone(ckind, i, memo) for i in node.text.split())
        return new_id

    def _own(self, track: Track, bars: Iterable[int]) -> list[etree._Element]:
        """Give a track private copies of its bars; return their (unique) beats."""
        memo: dict = {}
        slots_of = self._slots(track)
        for bar in bars:
            mb = self.master_bars[bar - 1]
            node = mb.find("Bars")
            slots = node.text.split()
            for s in slots_of:
                slots[s] = self._clone("Bar", slots[s], memo)
            node.text = " ".join(slots)
        return [self._els["Beat"][nid] for (kind, _), nid in memo.items() if kind == "Beat"]

    # ------------------------------------------------------- track editing

    @_edit
    def select_tracks(self, tracks: Iterable[int | str]) -> None:
        """Keep only these tracks, in this order (1-based numbers or names)."""
        chosen = [self.track(t) for t in tracks]
        if not chosen:
            raise ValueError("must keep at least one track")
        if len({t.index for t in chosen}) != len(chosen):
            raise ValueError("a track appears twice; use duplicate_track() to copy one")
        self._apply_track_layout([(t, t) for t in chosen])

    @_edit
    def remove_tracks(self, tracks: Iterable[int | str]) -> None:
        drop = {self.track(t).index for t in tracks}
        self.select_tracks([t.index for t in self.tracks if t.index not in drop])

    @_edit
    def duplicate_track(self, track: int | str, name: str | None = None, empty: bool = False) -> int:
        """Copy a track (instrument settings and, unless empty=True, its notes).

        The copy is placed right after the original; returns its number.
        """
        src = self.track(track)
        src_el = self._track_el(src)
        new_el = copy.deepcopy(src_el)
        new_el.set("id", str(max(int(t.get("id")) for t in self.root.findall("Tracks/Track")) + 1))
        name = name or f"{src.name} (copy)"
        new_el.find("Name").text = _cdata(name)
        if new_el.find("ShortName") is not None:
            new_el.find("ShortName").text = _cdata(name[:12])
        if empty:
            for text in new_el.findall("Lyrics/Line/Text"):
                text.text = _cdata("")
        src_el.addnext(new_el)
        new_track = Track(**{**src.__dict__, "id": new_el.get("id"), "name": name})
        layout = [(t, t) for t in self.tracks]
        layout.insert(src.index, (new_track, src))
        self._apply_track_layout(layout, empty_tracks={new_track.id} if empty else set())
        return src.index + 1

    def _apply_track_layout(self, layout: list[tuple[Track, Track]], empty_tracks: set[str] = frozenset()) -> None:
        """layout: [(track to keep, track whose bars/config it takes)], in order."""
        old_tracks = self.tracks
        slot_starts = {}
        pos = 0
        for t in old_tracks:
            slot_starts[t.id] = pos
            pos += t.staves
        for mb in self.master_bars:
            node = mb.find("Bars")
            old = node.text.split()
            new = []
            for keep, src in layout:
                for s in range(src.staves):
                    bid = old[slot_starts[src.id] + s]
                    if keep.id in empty_tracks:
                        bar = copy.deepcopy(self._els["Bar"][bid])
                        bar.find("Voices").text = "-1 -1 -1 -1"
                        xp = bar.find("XProperties")
                        if xp is not None:
                            bar.remove(xp)
                        bid = self._add("Bar", bar)
                    new.append(bid)
            node.text = " ".join(new)
        by_id = {t.get("id"): t for t in self.root.findall("Tracks/Track")}
        box = self.root.find("Tracks")
        keep_ids = [k.id for k, _ in layout]
        for tid, el in by_id.items():
            if tid not in keep_ids:
                box.remove(el)
        for el in [by_id[i] for i in keep_ids]:
            box.remove(el)
            box.append(el)
        self.root.find("MasterTrack/Tracks").text = " ".join(keep_ids)
        old_pos = {t.id: t.index - 1 for t in old_tracks}
        self._rewrite_track_files([old_pos[src.id] for _, src in layout], len(old_tracks))

    def _rewrite_track_files(self, mapping: list[int], old_n: int) -> None:
        """Update the binary side files after tracks were removed/reordered/copied.

        mapping[i] = old 0-based index of the track now at position i.
        """
        n = len(mapping)
        pc = self.files.get("PartConfiguration")
        if pc is not None:
            try:
                count = struct.unpack_from(">i", pc, 0)[0]
                views, off = [], 4
                for _ in range(count):
                    multi = pc[off]
                    k = struct.unpack_from(">i", pc, off + 1)[0]
                    views.append((multi, list(pc[off + 5 : off + 5 + k])))
                    off += 5 + k
                trailer = pc[off:]
                full_multi, flags = views[0]
                if len(flags) == len(views) - 1 == old_n:
                    new_views = [(full_multi, [flags[m] for m in mapping])] + [views[m + 1] for m in mapping]
                    out = struct.pack(">i", len(new_views))
                    for multi, fl in new_views:
                        out += bytes([multi]) + struct.pack(">i", len(fl)) + bytes(fl)
                    self.files["PartConfiguration"] = out + trailer
                else:
                    raise ValueError("unexpected layout")
            except (ValueError, IndexError, struct.error):
                del self.files["PartConfiguration"]
                self.warnings.append("dropped PartConfiguration (unrecognised layout); Guitar Pro will use defaults")
        lc = self.files.get("LayoutConfiguration")
        if lc is not None:
            if len(lc) == 16 + old_n and lc[12 : 12 + old_n] == b"\xff" * old_n:
                self.files["LayoutConfiguration"] = lc[:12] + b"\xff" * n + lc[12 + old_n :]
            else:
                del self.files["LayoutConfiguration"]
                self.warnings.append("dropped LayoutConfiguration (unrecognised layout)")
        misc = self.files.get("misc.xml")
        if misc is not None:
            self.files["misc.xml"] = re.sub(rb"<PreferredTrackCount>\d+</PreferredTrackCount>", f"<PreferredTrackCount>{n}</PreferredTrackCount>".encode(), misc)

    @_edit
    def rename_track(self, track: int | str, name: str, short_name: str | None = None) -> None:
        el = self._track_el(self.track(track))
        el.find("Name").text = _cdata(name)
        if el.find("ShortName") is not None:
            el.find("ShortName").text = _cdata(short_name or name[:12])

    # --------------------------------------------------------- bar editing

    @_edit
    def rearrange_bars(self, sequence: Iterable[int | None] | str, keep_repeats: bool = False) -> None:
        """Rebuild the score from a sequence of existing bar numbers.

        e.g. song.rearrange_bars("1-8,17-24,17-24,41-48") or a list; use None
        in a list to insert an empty bar. Bars may repeat. Tempo and other
        automations follow the bars they belong to. Repeat signs, alternate
        endings and jumps are removed unless keep_repeats=True (they rarely
        make sense in a new order).
        """
        seq = parse_ranges(sequence, self.bar_count) if isinstance(sequence, str) else list(sequence)
        if not seq:
            raise ValueError("empty bar sequence")
        old = self.master_bars
        for b in seq:
            if b is not None and not 1 <= b <= len(old):
                raise ValueError(f"bar {b} out of range 1-{len(old)}")
        new = []
        prev_src = old[0]
        for b in seq:
            if b is None:
                mb = copy.deepcopy(prev_src)
                for tag in ("Section", "Repeat", "AlternateEndings", "Directions", "Fermatas", "DoubleBar"):
                    for e in mb.findall(tag):
                        mb.remove(e)
                slots = []
                for bid in mb.find("Bars").text.split():
                    bar = copy.deepcopy(self._els["Bar"][bid])
                    bar.find("Voices").text = "-1 -1 -1 -1"
                    slots.append(self._add("Bar", bar))
                mb.find("Bars").text = " ".join(slots)
            else:
                prev_src = old[b - 1]
                mb = copy.deepcopy(prev_src)
                if not keep_repeats:
                    for tag in ("Repeat", "AlternateEndings", "Directions"):
                        for e in mb.findall(tag):
                            mb.remove(e)
            new.append(mb)
        box = self.root.find("MasterBars")
        for mb in old:
            box.remove(mb)
        for mb in new:
            mb.tail = "\n"
            box.append(mb)
        for autos in self.root.iter("Automations"):
            _remap_timed(autos, "Automation", seq, lambda e: int(_text(e, "Bar", "0")), _set_bar_child, lambda e: float(_text(e, "Position", "0")), lambda e: _text(e, "Type"), lambda e: _text(e, "Value"))
        for bc in self.root.iter("BankChanges"):
            _remap_timed(bc, "BankChange", seq, lambda e: int(e.get("barIndex", "0")), lambda e, k: e.set("barIndex", str(k)), lambda e: float(e.get("tickOffset", "0")), lambda e: "bank", lambda e: e.get("bankId", ""))
        self._reset_system_layouts()

    def _reset_system_layouts(self) -> None:
        n = self.bar_count
        for holder, default_tag, list_tag in [(self.root.find("Score"), "ScoreSystemsDefaultLayout", "ScoreSystemsLayout")] + [
            (t, "SystemsDefautLayout", "SystemsLayout") for t in self.root.findall("Tracks/Track")
        ]:
            if holder is None or holder.find(list_tag) is None:
                continue
            d = int(_text(holder, default_tag, "4") or 4) or 4
            per = [d] * (n // d) + ([n % d] if n % d else [])
            holder.find(list_tag).text = " ".join(map(str, per or [d]))

    @_edit
    def clear_bars(self, track: int | str, bars: Iterable[int] | str) -> None:
        """Remove all notes of a track in the given bars."""
        tr = self.track(track)
        for bar in parse_ranges(bars, self.bar_count):
            node = self.master_bars[bar - 1].find("Bars")
            slots = node.text.split()
            for s in self._slots(tr):
                el = copy.deepcopy(self._els["Bar"][slots[s]])
                el.find("Voices").text = "-1 -1 -1 -1"
                slots[s] = self._add("Bar", el)
            node.text = " ".join(slots)

    @_edit
    def copy_bars(self, src_bars: Iterable[int] | str, dst_bar: int, track: int | str, src_track: int | str | None = None) -> None:
        """Copy a track's content from src_bars onto consecutive bars from dst_bar.

        src_track defaults to track; when different, both must be the same
        kind of instrument with the same number of staves (and for stringed
        instruments the frets are copied as they are).
        """
        dst = self.track(track)
        src = self.track(src_track) if src_track is not None else dst
        if src.staves != dst.staves:
            raise ValueError("tracks have different numbers of staves")
        bars = parse_ranges(src_bars, self.bar_count)
        if dst_bar + len(bars) - 1 > self.bar_count:
            raise ValueError("copy would run past the last bar; add bars with rearrange_bars first")
        ids = [[self._bar_id(src, b, s) for s in range(1, src.staves + 1)] for b in bars]
        for k, staff_ids in enumerate(ids):
            node = self.master_bars[dst_bar + k - 1].find("Bars")
            slots = node.text.split()
            for s, bid in zip(self._slots(dst), staff_ids):
                slots[s] = bid
            node.text = " ".join(slots)

    # ------------------------------------------------------------ transpose

    @_edit
    def transpose(self, semitones: int, tracks: Iterable[int | str] | None = None, bars: Iterable[int] | str | None = None, update_key: bool | None = None) -> list[str]:
        """Transpose notes. Drum tracks are never changed.

        Stringed notes keep their string where possible and move to another
        string when the fret would leave 0..24. The key signature is updated
        when every pitched track is transposed over the whole song (or when
        update_key=True). Returns a list of warnings.
        """
        all_pitched = [t for t in self.tracks if t.kind != "drums"]
        trs = [self.track(t) for t in tracks] if tracks else all_pitched
        bar_list = parse_ranges(bars, self.bar_count) if bars is not None else list(range(1, self.bar_count + 1))
        warnings: list[str] = []
        for tr in trs:
            if tr.kind == "drums":
                continue
            done: set[str] = set()  # notes can be shared between beats: move each once
            for beat in self._own(tr, bar_list):
                notes = [self._els["Note"][n] for n in _ids(_text(beat, "Notes")) if n in self._els["Note"]]
                used: set[int] = set()
                pending = []
                for note in notes:
                    props = {p.get("name"): p for p in note.findall("Properties/Property")}
                    stringed = "Fret" in props and "String" in props and bool(tr.tuning)
                    if note.get("id") in done:
                        if stringed:
                            used.add(int(_text(props["String"], "String")))
                        continue
                    done.add(note.get("id"))
                    if stringed:
                        string = int(_text(props["String"], "String"))
                        old_fret = int(_text(props["Fret"], "Fret"))
                        fret = old_fret + semitones
                        if 0 <= fret <= max(MAX_FRET, old_fret) and string not in used:
                            props["Fret"].find("Fret").text = str(fret)
                            used.add(string)
                        else:
                            pending.append((tr.tuning[string] + tr.capo + fret, string, props))
                    elif "Octave" in props:
                        pitch = int(_text(props["Octave"], "Number")) * 12 + int(_text(props.get("Tone"), "Step", "0") or 0) + semitones
                        props["Octave"].find("Number").text = str(pitch // 12)
                        tone = props.get("Tone")
                        if tone is None:
                            tone = etree.SubElement(note.find("Properties"), "Property", name="Tone")
                            etree.SubElement(tone, "Step")
                        tone.find("Step").text = str(pitch % 12)
                    elif "Midi" in props:
                        num = props["Midi"].find("Number")
                        num.text = str(int(num.text) + semitones)
                    else:
                        continue
                    acc = note.find("Accidental")
                    if acc is not None:
                        acc.text = "Natural"
                # Notes that left the fretboard: move to another string, highest
                # first, and only as a last resort to another octave.
                for pitch, string, props in sorted(pending, key=lambda t: -t[0]):
                    placed = None
                    for target in (pitch, pitch - 12, pitch + 12, pitch - 24, pitch + 24):
                        options = [(abs(s - string), s, target - tr.tuning[s] - tr.capo) for s in range(len(tr.tuning)) if s not in used and 0 <= target - tr.tuning[s] - tr.capo <= MAX_FRET]
                        if options:
                            placed = (target, *min(options)[1:])
                            break
                    if placed is None:
                        fret = min(max(pitch - tr.tuning[string] - tr.capo, 0), MAX_FRET)
                        props["Fret"].find("Fret").text = str(fret)
                        warnings.append(f"{tr.name}: no free string for {music.pitch_name(pitch)}; clamped to fret {fret}")
                        continue
                    target, s, fret = placed
                    props["String"].find("String").text = str(s)
                    props["Fret"].find("Fret").text = str(fret)
                    used.add(s)
                    if target != pitch:
                        warnings.append(f"{tr.name}: {music.pitch_name(pitch)} does not fit on the fretboard with the other notes; moved to {music.pitch_name(target)}")
        full = {t.index for t in trs} >= {t.index for t in all_pitched} and len(bar_list) == self.bar_count
        if update_key or (update_key is None and full):
            for mb in self.master_bars:
                ac = mb.find("Key/AccidentalCount")
                if ac is not None:
                    ac.text = str(music.transpose_key_signature(int(ac.text), semitones))
        self.warnings.extend(warnings)
        return warnings

    # ---------------------------------------------------------------- tempo

    def _tempo_autos(self) -> list[etree._Element]:
        return [a for a in self.root.findall("MasterTrack/Automations/Automation") if _text(a, "Type") == "Tempo"]

    @_edit
    def set_tempo(self, bpm: float, bar: int | None = None) -> None:
        """Set one tempo for the whole song, or add/replace a change at `bar`."""
        autos = self._tempo_autos()
        box = self.root.find("MasterTrack/Automations")
        if box is None:
            box = etree.SubElement(self.root.find("MasterTrack"), "Automations")
        if bar is None:
            for a in autos:
                box.remove(a)
            autos = []
            bar = 1
        for a in autos:
            if int(_text(a, "Bar", "0")) == bar - 1 and float(_text(a, "Position", "0")) == 0:
                a.find("Value").text = f"{bpm:g} 2"
                return
        a = etree.SubElement(box, "Automation")
        for tag, val in (("Type", "Tempo"), ("Linear", "false"), ("Bar", str(bar - 1)), ("Position", "0"), ("Visible", "true"), ("Value", f"{bpm:g} 2")):
            etree.SubElement(a, tag).text = val
        a.tail = "\n"

    @_edit
    def scale_tempo(self, factor: float) -> None:
        for a in self._tempo_autos():
            parts = _text(a, "Value").split()
            parts[0] = f"{round(float(parts[0]) * factor, 2):g}"
            a.find("Value").text = " ".join(parts)

    # ------------------------------------------------------ writing notes

    def _rhythm_id(self, value: str, dots: int, tuplet: tuple[int, int] | None) -> str:
        key = (value, dots, tuplet)
        if key in self._rhythm_cache:
            return self._rhythm_cache[key]
        el = etree.Element("Rhythm")
        etree.SubElement(el, "NoteValue").text = value
        if dots:
            etree.SubElement(el, "AugmentationDot", count=str(dots))
        if tuplet:
            etree.SubElement(el, "PrimaryTuplet", num=str(tuplet[0]), den=str(tuplet[1]))
        rid = self._add("Rhythm", el)
        self._rhythm_cache[key] = rid
        return rid

    def _make_note(self, spec: dict, tr: Track, flats: bool) -> str:
        el = etree.Element("Note")
        if spec.get("tie_origin") or spec.get("tie_dest"):
            etree.SubElement(el, "Tie", origin="true" if spec.get("tie_origin") else "false", destination="true" if spec.get("tie_dest") else "false")
        flags = set(spec.get("flags", ()))
        if "lr" in flags:
            etree.SubElement(el, "LetRing")
        if "vib" in flags:
            etree.SubElement(el, "Vibrato").text = "Slight"
        accent = (1 if "stac" in flags else 0) | (4 if "hacc" in flags else 0) | (8 if "acc" in flags else 0)
        if accent:
            etree.SubElement(el, "Accent").text = str(accent)
        if "ghost" in flags:
            etree.SubElement(el, "AntiAccent").text = "Normal"
        props = etree.SubElement(el, "Properties")

        def prop(name: str, child: str, value: str | None = None) -> None:
            p = etree.SubElement(props, "Property", name=name)
            c = etree.SubElement(p, child)
            if value is not None:
                c.text = value

        if "string" in spec:
            prop("Fret", "Fret", str(spec["fret"]))
            prop("String", "String", str(spec["string"]))
        elif "drum" in spec:
            prop("Element", "Element", str(spec["drum"][0]))
            prop("Variation", "Variation", str(spec["drum"][1]))
        else:
            prop("Octave", "Number", str(spec["pitch"] // 12))
            prop("Tone", "Step", str(spec["pitch"] % 12))
        for flag, name in (("pm", "PalmMuted"), ("x", "Muted"), ("h", "HopoOrigin"), ("hd", "HopoDestination")):
            if flag in flags:
                prop(name, "Enable")
        pitch = spec.get("pitch")
        black = pitch is not None and pitch % 12 in (1, 3, 6, 8, 10)
        etree.SubElement(el, "Accidental").text = ("Flat" if flats else "Sharp") if black else "Natural"
        return self._add("Note", el)

    def _make_beat(self, spec: dict, tr: Track, flats: bool, chord_ids: dict[str, str]) -> str:
        el = etree.Element("Beat")
        if spec.get("grace"):
            etree.SubElement(el, "GraceNotes").text = "BeforeBeat"
        etree.SubElement(el, "Dynamic").text = spec["dynamic"]
        etree.SubElement(el, "Rhythm", ref=self._rhythm_id(*spec["rhythm"]))
        if spec.get("chord"):
            cid = chord_ids.get(spec["chord"])
            if cid is not None:
                etree.SubElement(el, "Chord").text = _cdata(cid)
            else:
                self.warnings.append(f"{tr.name}: no chord diagram named {spec['chord']!r}; chord label skipped")
        if spec["notes"]:
            etree.SubElement(el, "Notes").text = " ".join(self._make_note(n, tr, flats) for n in spec["notes"])
        props = etree.SubElement(el, "Properties")
        for name in _WHAMMY_PROPS:
            etree.SubElement(etree.SubElement(props, "Property", name=name), "Float").text = "0.000000"
        if spec.get("lyric"):
            ly = etree.SubElement(el, "Lyrics")
            for k in range(5):
                etree.SubElement(ly, "Line").text = _cdata(spec["lyric"] if k == 0 else "")
        return self._add("Beat", el)

    def parse_notation(self, track: int | str | Track, text: str) -> list[dict]:
        """Parse compact beat notation into beat specs (see format_track)."""
        tr = self.track(track)
        return _parse_beats(text, tr)

    @_edit
    def set_bar(self, track: int | str, bar: int, notation: str, staff: int = 1, voice: int = 1, allow_incomplete: bool = False) -> None:
        """Replace one voice of one bar with notes written in compact notation.

        Example (guitar): song.set_bar("Steel", 5, "4:G2@6/0,D3@5/0,G3@4/0 4:r 2:B3@2/0~")
        Pitches may be given alone ("4:C4,E4,G4") on stringed tracks; strings
        and frets are then chosen automatically.
        """
        tr = self.track(track)
        if not 1 <= bar <= self.bar_count:
            raise IndexError(f"bar {bar} out of range 1-{self.bar_count}")
        if not 1 <= voice <= 4:
            raise ValueError("voice must be 1-4")
        if not 1 <= staff <= tr.staves:
            raise ValueError(f"track {tr.name} has {tr.staves} staff/staves")
        beats = _parse_beats(notation, tr)
        total = sum(music.rhythm_ticks(*b["rhythm"]) for b in beats if not b.get("grace"))
        length = self.bar_ticks(bar)
        if total > length:
            raise ValueError(f"bar {bar} holds {music.fmt_quarters(length)} quarter notes but the notation has {music.fmt_quarters(total)}")
        if total < length and not allow_incomplete:
            raise ValueError(
                f"bar {bar} holds {music.fmt_quarters(length)} quarter notes but the notation has {music.fmt_quarters(total)}; "
                "fill it with rests or pass allow_incomplete=True"
            )
        flats = self.uses_flats(bar)
        prev_dyn = "MF"
        existing = self.bar_content(tr, bar)[staff - 1]
        if len(existing) >= voice and existing[voice - 1]:
            prev_dyn = existing[voice - 1][0]["dynamic"]
        for b in beats:
            prev_dyn = b["dynamic"] = b.get("dynamic") or prev_dyn
        chord_ids = {v: k for k, v in self._chord_names(self._track_el(tr)).items()}
        beat_ids = [self._make_beat(b, tr, flats, chord_ids) for b in beats]
        node = self.master_bars[bar - 1].find("Bars")
        slots = node.text.split()
        slot = self._slots(tr)[staff - 1]
        new_bar = copy.deepcopy(self._els["Bar"][slots[slot]])
        voices = (new_bar.find("Voices").text or "-1 -1 -1 -1").split()
        voices += ["-1"] * (4 - len(voices))
        if beat_ids:
            v = etree.Element("Voice")
            etree.SubElement(v, "Beats").text = " ".join(beat_ids)
            voices[voice - 1] = self._add("Voice", v)
        else:
            voices[voice - 1] = "-1"
        new_bar.find("Voices").text = " ".join(voices)
        slots[slot] = self._add("Bar", new_bar)
        node.text = " ".join(slots)

    @_edit
    def set_bars(self, track: int | str, start_bar: int, notation: str, staff: int = 1, voice: int = 1) -> int:
        """Write several consecutive bars; separate bars with '|'. Returns bars written."""
        chunks = [c.strip() for c in notation.split("|")]
        chunks = [c for c in chunks if c]
        for k, chunk in enumerate(chunks):
            self.set_bar(track, start_bar + k, chunk, staff=staff, voice=voice)
        return len(chunks)

    # ---------------------------------------------------------- compaction

    def _unshare_bars_and_voices(self) -> None:
        """Give every bar slot its own Bar and every Bar its own Voices.

        Guitar Pro shares Beats, Notes and Rhythms between bars, but never Bars
        or Voices; readers such as alphaTab attach a Bar/Voice object to one
        place only and break if an id is used twice. Edits here may share them
        (copy_bars, repeated sections in rearrange_bars, duplicate_track), so
        they are split again before writing.
        """
        used_bars: set[str] = set()
        used_voices: set[str] = set()
        for mb in self.master_bars:
            node = mb.find("Bars")
            slots = node.text.split()
            for k, bid in enumerate(slots):
                if bid not in self._els["Bar"]:
                    continue
                if bid in used_bars:
                    bid = slots[k] = self._add("Bar", copy.deepcopy(self._els["Bar"][bid]))
                used_bars.add(bid)
                vnode = self._els["Bar"][bid].find("Voices")
                voices = _ids(vnode.text)
                for j, vid in enumerate(voices):
                    if vid == "-1" or vid not in self._els["Voice"]:
                        continue
                    if vid in used_voices:
                        vid = voices[j] = self._add("Voice", copy.deepcopy(self._els["Voice"][vid]))
                    used_voices.add(vid)
                vnode.text = " ".join(voices)
            node.text = " ".join(slots)

    def _compact(self) -> None:
        """Make ids valid for Guitar Pro (no shared Bars/Voices), drop
        unreachable elements and renumber ids densely (as GP writes them)."""
        self._unshare_bars_and_voices()
        order: dict[str, dict[str, str]] = {k: {} for k in _KINDS}

        def visit(kind: str, old: str) -> str:
            seen = order[kind]
            if old in seen:
                return seen[old]
            seen[old] = str(len(seen))
            el = self._els[kind][old]
            if kind == "Bar":
                node = el.find("Voices")
                node.text = " ".join("-1" if v == "-1" or v not in self._els["Voice"] else visit("Voice", v) for v in _ids(node.text))
            elif kind == "Voice":
                node = el.find("Beats")
                node.text = " ".join(visit("Beat", b) for b in _ids(node.text) if b in self._els["Beat"])
            elif kind == "Beat":
                rh = el.find("Rhythm")
                rh.set("ref", visit("Rhythm", rh.get("ref")))
                node = el.find("Notes")
                if node is not None:
                    node.text = " ".join(visit("Note", n) for n in _ids(node.text) if n in self._els["Note"])
            return seen[old]

        # visit() memoises by old id, so each element is rewritten exactly once.
        for mb in self.master_bars:
            node = mb.find("Bars")
            node.text = " ".join(visit("Bar", b) for b in node.text.split())
        for kind in _KINDS:
            box = self._box(kind)
            for el in box.findall(kind):
                box.remove(el)
            new_items = {}
            for old, new in sorted(order[kind].items(), key=lambda kv: int(kv[1])):
                el = self._els[kind][old]
                el.set("id", new)
                el.tail = "\n"
                box.append(el)
                new_items[new] = el
            self._els[kind] = new_items
        track_els = self._track_elements()
        for i, el in enumerate(track_els):
            el.set("id", str(i))
        self.root.find("MasterTrack/Tracks").text = " ".join(str(i) for i in range(len(track_els)))
        self._reindex()


# ---------------------------------------------------------------- helpers


def _compress_ranges(nums: list[int]) -> str:
    if not nums:
        return ""
    out, start, prev = [], nums[0], nums[0]
    for n in nums[1:] + [None]:
        if n is not None and n == prev + 1:
            prev = n
            continue
        out.append(f"{start}" if start == prev else f"{start}-{prev}")
        if n is not None:
            start = prev = n
    return ",".join(out)


def _set_bar_child(el: etree._Element, k: int) -> None:
    el.find("Bar").text = str(k)


def _remap_timed(container, tag, seq, get_bar, set_bar, get_pos, get_type, get_value) -> None:
    """Re-time bar-anchored events (automations, bank changes) to a new bar order."""
    items = container.findall(tag)
    if not items:
        return
    by_type: dict[str, list] = defaultdict(list)
    for el in items:
        by_type[get_type(el)].append(el)
        container.remove(el)
    new = []
    for _, els in by_type.items():
        els.sort(key=lambda e: (get_bar(e), get_pos(e)))
        prev_value = None
        for k, src in enumerate(seq):
            if src is None:
                continue
            j = src - 1
            here = [e for e in els if get_bar(e) == j]
            before = [e for e in els if get_bar(e) < j]
            want = before[-1] if before else None
            if want is not None and not any(get_pos(e) == 0 for e in here) and get_value(want) != prev_value:
                c = copy.deepcopy(want)
                set_bar(c, k)
                if c.find("Position") is not None:
                    c.find("Position").text = "0"
                new.append((k, 0.0, c))
                prev_value = get_value(want)
            for e in here:
                c = copy.deepcopy(e)
                set_bar(c, k)
                new.append((k, get_pos(e), c))
                prev_value = get_value(e)
    for _, _, el in sorted(new, key=lambda t: (t[0], t[1])):
        container.append(el)


def _fmt_note(n: dict) -> str:
    if "drum" in n:
        body = n["drum"]
    elif "string" in n:
        body = f"{n.get('name', '?')}@{n['string']}/{n['fret']}"
    else:
        body = n.get("name", "?")
    if n.get("tie_dest"):
        body = "~" + body
    if n.get("tie_origin"):
        body += "~"
    if n.get("flags"):
        body += "{" + ",".join(n["flags"]) + "}"
    return body


def _beat_json(b: dict) -> dict:
    out = {"start": float(Fraction(b["start"]) / 960), "length": float(Fraction(b["ticks"]) / 960), "dur": b["dur"]}
    if b["rest"]:
        out["rest"] = True
    else:
        out["notes"] = [{k: v for k, v in n.items()} for n in b["notes"]]
    for k in ("chord", "lyric", "grace", "text"):
        if k in b:
            out[k] = b[k]
    out["dynamic"] = b["dynamic"]
    return out


_TOKEN_RE = re.compile(r'(?:"[^"]*"|\[[^\]]*\]|\{[^}]*\}|[^\s"\[{|])+')
_BEAT_RE = re.compile(r'^(g)?([0-9.t/]+):([^\[\]"!]+?)((?:\[[^\]]*\]|"[^"]*"|![a-zA-Z]+)*)$')
_NOTE_RE = re.compile(r"(~?)([^,{~]+)(~?)(\{[^}]*\})?")
_KNOWN_FLAGS = {"stac", "hacc", "acc", "ghost", "lr", "vib", "pm", "x", "h", "hd"}


def _parse_beats(text: str, tr: Track) -> list[dict]:
    beats = []
    for tok in _TOKEN_RE.findall(text):
        m = _BEAT_RE.match(tok)
        if not m:
            raise ValueError(f"cannot parse beat {tok!r}; expected DURATION:NOTES e.g. 4:C4 or 8:r")
        grace, dur, notes_txt, extras = m.groups()
        spec: dict = {"rhythm": music.parse_duration(dur), "notes": []}
        if grace:
            spec["grace"] = True
        for extra in re.findall(r'\[[^\]]*\]|"[^"]*"|![a-zA-Z]+', extras or ""):
            if extra.startswith("["):
                spec["chord"] = extra[1:-1]
            elif extra.startswith('"'):
                spec["lyric"] = extra[1:-1]
            else:
                dyn = extra[1:].upper()
                if dyn not in DYNAMICS:
                    raise ValueError(f"unknown dynamic {extra!r}; use one of {[d.lower() for d in DYNAMICS]}")
                spec["dynamic"] = dyn
        notes_txt = notes_txt.strip()
        if notes_txt != "r":
            pos = 0
            for nm in _NOTE_RE.finditer(notes_txt):
                if nm.start() != pos:
                    raise ValueError(f"cannot parse notes {notes_txt!r}")
                pos = nm.end() + (1 if nm.end() < len(notes_txt) and notes_txt[nm.end()] == "," else 0)
                spec["notes"].append(_parse_note(nm, tr))
            if pos < len(notes_txt):
                raise ValueError(f"cannot parse notes {notes_txt!r}")
            if tr.kind == "stringed":
                _place_on_strings(spec["notes"], tr)
        beats.append(spec)
    return beats


def _parse_note(m: re.Match, tr: Track) -> dict:
    dest, body, origin, flags = m.groups()
    body = body.strip()
    note: dict = {}
    if dest:
        note["tie_dest"] = True
    if origin:
        note["tie_origin"] = True
    if flags:
        fl = [f.strip() for f in flags[1:-1].split(",") if f.strip()]
        unknown = set(fl) - _KNOWN_FLAGS
        if unknown:
            raise ValueError(f"unsupported note flags {sorted(unknown)}; supported: {sorted(_KNOWN_FLAGS)}")
        note["flags"] = fl
    if tr.kind == "drums":
        note["drum"] = music.parse_drum(body, tr.instrument)
        return note
    pitch_txt, _, pos_txt = body.partition("@")
    if pitch_txt:
        note["pitch"] = music.parse_pitch(pitch_txt)
    if pos_txt:
        if tr.kind != "stringed":
            raise ValueError(f"{tr.name} is not a stringed track; '@string/fret' is not allowed")
        sm = re.fullmatch(r"(\d+)/(\d+)", pos_txt)
        if not sm:
            raise ValueError(f"bad string/fret {pos_txt!r}; expected e.g. @2/3 (string 2, fret 3)")
        string_no, fret = int(sm.group(1)), int(sm.group(2))
        n = len(tr.tuning)
        if not 1 <= string_no <= n:
            raise ValueError(f"{tr.name} has strings 1-{n}")
        idx = n - string_no
        pitch = tr.tuning[idx] + tr.capo + fret
        if "pitch" in note and note["pitch"] != pitch:
            raise ValueError(
                f"{body}: string {string_no} fret {fret} sounds {music.pitch_name(pitch)}, not {pitch_txt}"
                + (f" (capo {tr.capo})" if tr.capo else "")
            )
        note.update(pitch=pitch, string=idx, fret=fret)
    if "pitch" not in note:
        raise ValueError(f"note {body!r} needs a pitch")
    return note


def _place_on_strings(notes: list[dict], tr: Track) -> None:
    used = {n["string"] for n in notes if "string" in n}
    if len(used) != sum(1 for n in notes if "string" in n):
        raise ValueError("two notes on the same string in one beat")
    for n in sorted((n for n in notes if "string" not in n), key=lambda n: -n["pitch"]):
        options = [(n["pitch"] - tr.tuning[s] - tr.capo, -s, s) for s in range(len(tr.tuning)) if s not in used and 0 <= n["pitch"] - tr.tuning[s] - tr.capo <= MAX_FRET]
        if not options:
            raise ValueError(f"cannot place {music.pitch_name(n['pitch'])} on {tr.name} (tuning {' '.join(tr.tuning_names())}, capo {tr.capo})")
        fret, _, s = min(options)
        n["string"], n["fret"] = s, fret
        used.add(s)
