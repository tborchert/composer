"""Music theory helpers: pitches, durations, drums, chord and key guessing."""

from __future__ import annotations

import re
from fractions import Fraction

# ------------------------------------------------------------------ pitches

SHARP_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLAT_NAMES = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
_STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_PITCH_RE = re.compile(r"^([A-Ga-g])(##|bb|#|b|x)?(-?\d+)$")


def pitch_name(midi: int, flats: bool = False) -> str:
    """MIDI number -> scientific pitch name (60 -> 'C4')."""
    names = FLAT_NAMES if flats else SHARP_NAMES
    return f"{names[midi % 12]}{midi // 12 - 1}"


def pitch_class_name(pc: int, flats: bool = False) -> str:
    return (FLAT_NAMES if flats else SHARP_NAMES)[pc % 12]


def parse_pitch(text: str) -> int:
    """Scientific pitch name -> MIDI number ('C4' -> 60, 'Bb2' -> 46)."""
    m = _PITCH_RE.match(text.strip())
    if not m:
        raise ValueError(f"not a pitch name: {text!r} (expected e.g. C4, F#3, Bb2)")
    step, acc, octave = m.groups()
    value = _STEP[step.upper()] + (int(octave) + 1) * 12
    value += {None: 0, "#": 1, "x": 2, "##": 2, "b": -1, "bb": -2}[acc]
    return value


# ---------------------------------------------------------------- durations

TICKS_PER_QUARTER = 960
NOTE_VALUES = {  # GPIF NoteValue -> (short code, ticks)
    "Whole": ("1", 3840),
    "Half": ("2", 1920),
    "Quarter": ("4", 960),
    "Eighth": ("8", 480),
    "16th": ("16", 240),
    "32nd": ("32", 120),
    "64th": ("64", 60),
    "128th": ("128", 30),
}
CODE_TO_VALUE = {code: name for name, (code, _) in NOTE_VALUES.items()}
DEFAULT_TUPLET_DEN = {2: 3, 3: 2, 4: 3, 5: 4, 6: 4, 7: 4, 9: 8, 10: 8, 11: 8, 12: 8, 13: 8}
_DUR_RE = re.compile(r"^(1|2|4|8|16|32|64|128)(\.{0,2})(?:t(\d+)(?:/(\d+))?)?$")


def rhythm_ticks(value: str, dots: int = 0, tuplet: tuple[int, int] | None = None) -> Fraction:
    base = Fraction(NOTE_VALUES[value][1])
    total = base
    add = base
    for _ in range(dots):
        add /= 2
        total += add
    if tuplet:
        num, den = tuplet
        total = total * den / num
    return total


def rhythm_code(value: str, dots: int = 0, tuplet: tuple[int, int] | None = None) -> str:
    code = NOTE_VALUES[value][0] + "." * dots
    if tuplet:
        num, den = tuplet
        code += f"t{num}" if DEFAULT_TUPLET_DEN.get(num) == den else f"t{num}/{den}"
    return code


def parse_duration(code: str) -> tuple[str, int, tuple[int, int] | None]:
    """'8.' -> ('Eighth', 1, None); '8t3' -> ('Eighth', 0, (3, 2)); '16t5/4'."""
    m = _DUR_RE.match(code)
    if not m:
        raise ValueError(
            f"bad duration {code!r}: use 1 2 4 8 16 32 64 (+ '.' dots, + tN or tN/M for tuplets)"
        )
    base, dots, num, den = m.groups()
    tuplet = None
    if num:
        n = int(num)
        if den:
            d = int(den)
        elif n in DEFAULT_TUPLET_DEN:
            d = DEFAULT_TUPLET_DEN[n]
        else:
            raise ValueError(f"tuplet t{n} needs an explicit ratio, e.g. t{n}/8")
        tuplet = (n, d)
    return CODE_TO_VALUE[base], len(dots), tuplet


def fmt_quarters(ticks: Fraction | int) -> str:
    """Ticks -> quarter notes as a compact number ('1.5', '1/3')."""
    q = Fraction(ticks) / TICKS_PER_QUARTER
    if q.denominator == 1:
        return str(q.numerator)
    as_float = float(q)
    if round(as_float, 4) == as_float:
        return f"{as_float:g}"
    return f"{q.numerator}/{q.denominator}"


# -------------------------------------------------------------------- drums
# Guitar Pro 6 stores drum notes as (Element, Variation). Names and the
# nearest General MIDI note for each.

DRUM_ELEMENTS: dict[int, tuple[str, list[tuple[str, int]]]] = {
    0: ("kick", [("kick", 36), ("kick", 35), ("kick", 36)]),
    1: ("snare", [("snare", 38), ("snare-rim", 40), ("snare-side", 37)]),
    2: ("cowbell-low", [("cowbell-low", 56), ("cowbell-low-tip", 56), ("cowbell-low", 56)]),
    3: ("cowbell", [("cowbell", 56), ("cowbell-tip", 56), ("cowbell", 56)]),
    4: ("cowbell-high", [("cowbell-high", 56), ("cowbell-high-tip", 56), ("cowbell-high", 56)]),
    5: ("tom-floor", [("tom-floor", 41), ("tom-floor", 41), ("tom-floor", 41)]),
    6: ("tom-low", [("tom-low", 45), ("tom-low", 45), ("tom-low", 45)]),
    7: ("tom-mid", [("tom-mid", 47), ("tom-mid", 47), ("tom-mid", 47)]),
    8: ("tom-high", [("tom-high", 48), ("tom-high", 48), ("tom-high", 48)]),
    9: ("tom-very-high", [("tom-very-high", 50), ("tom-very-high", 50), ("tom-very-high", 50)]),
    10: ("hihat", [("hh", 42), ("hh-half", 42), ("hh-open", 46)]),
    11: ("hihat-pedal", [("hh-pedal", 44), ("hh-pedal", 44), ("hh-pedal", 44)]),
    12: ("crash", [("crash", 57), ("crash-choke", 57), ("crash", 57)]),
    13: ("crash-high", [("crash-high", 49), ("crash-high-choke", 49), ("crash-high", 49)]),
    14: ("splash", [("splash", 55), ("splash-choke", 55), ("splash", 55)]),
    15: ("ride", [("ride", 51), ("ride-edge", 59), ("ride-bell", 53)]),
    16: ("china", [("china", 52), ("china-choke", 52), ("china", 52)]),
}
DRUM_BY_NAME: dict[str, tuple[int, int]] = {}
for _el, (_, _vars) in DRUM_ELEMENTS.items():
    for _v, (_name, _) in enumerate(_vars):
        DRUM_BY_NAME.setdefault(_name, (_el, _v))
_DRUM_RAW = re.compile(r"^d(\d+)\.(\d+)$")


KIT_INSTRUMENT = "drmkt"


def drum_name(element: int | None, variation: int | None, instrument: str = KIT_INSTRUMENT) -> str:
    """Readable name of a GP6 percussion note.

    Element numbers are per instrument: the table above is for the drum kit
    ("drmkt"); other percussion (shaker "shkr", ...) is named after the
    instrument, e.g. "shkr" or "shkr.1.0".
    """
    if element is None:
        return "d?"
    variation = variation or 0
    if instrument != KIT_INSTRUMENT:
        return instrument if (element, variation) == (0, 0) else f"{instrument}.{element}.{variation}"
    info = DRUM_ELEMENTS.get(element)
    if info and variation < len(info[1]):
        return info[1][variation][0]
    return f"d{element}.{variation}"


def drum_midi(element: int | None, variation: int | None, instrument: str = KIT_INSTRUMENT) -> int | None:
    info = DRUM_ELEMENTS.get(element) if element is not None and instrument == KIT_INSTRUMENT else None
    if info and (variation or 0) < len(info[1]):
        return info[1][variation or 0][1]
    return None


def parse_drum(text: str, instrument: str = KIT_INSTRUMENT) -> tuple[int, int]:
    if instrument == KIT_INSTRUMENT and text in DRUM_BY_NAME:
        return DRUM_BY_NAME[text]
    m = _DRUM_RAW.match(text)
    if m:
        return int(m.group(1)), int(m.group(2))
    if instrument != KIT_INSTRUMENT:
        if text == instrument:
            return 0, 0
        m = re.fullmatch(re.escape(instrument) + r"\.(\d+)\.(\d+)", text)
        if m:
            return int(m.group(1)), int(m.group(2))
        raise ValueError(f"unknown percussion note {text!r} for {instrument}; use {instrument!r}, '{instrument}.E.V' or dE.V")
    raise ValueError(f"unknown drum {text!r}; use one of {sorted(DRUM_BY_NAME)} or dE.V")


# ------------------------------------------------------------------- chords

CHORD_TEMPLATES: list[tuple[str, tuple[int, ...]]] = [
    ("", (0, 4, 7)),
    ("m", (0, 3, 7)),
    ("7", (0, 4, 7, 10)),
    ("maj7", (0, 4, 7, 11)),
    ("m7", (0, 3, 7, 10)),
    ("sus4", (0, 5, 7)),
    ("sus2", (0, 2, 7)),
    ("add9", (0, 2, 4, 7)),
    ("6", (0, 4, 7, 9)),
    ("m6", (0, 3, 7, 9)),
    ("dim", (0, 3, 6)),
    ("m7b5", (0, 3, 6, 10)),
    ("aug", (0, 4, 8)),
    ("5", (0, 7)),
]


def guess_chord(weights: dict[int, float], bass: int | None = None, flats: bool = False) -> str:
    """Name the chord best matching pitch-class weights. Heuristic."""
    total = sum(weights.values())
    if total <= 0:
        return "-"
    present = {pc for pc, w in weights.items() if w > 0}
    if len(present) == 1:
        return pitch_class_name(next(iter(present)), flats)
    best = None
    for root in range(12):
        for suffix, tpl in CHORD_TEMPLATES:
            tones = {(root + t) % 12 for t in tpl}
            covered = sum(weights.get(pc, 0) for pc in tones)
            extra = total - covered
            missing = sum(1 for pc in tones if weights.get(pc, 0) == 0)
            score = covered - 1.2 * extra - 0.35 * total * missing / len(tones) - 0.02 * total * len(tpl)
            if bass is not None and bass % 12 == root:
                score += 0.15 * total
            if weights.get(root, 0) == 0:
                score -= 0.5 * total
            if best is None or score > best[0]:
                best = (score, root, suffix, tones)
    _, root, suffix, tones = best
    name = pitch_class_name(root, flats) + suffix
    if bass is not None and bass % 12 != root and bass % 12 in tones:
        name += "/" + pitch_class_name(bass, flats)
    return name


# ---------------------------------------------------------------------- key

_MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
_MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]


def guess_key(weights: dict[int, float]) -> str:
    """Krumhansl-Schmuckler key estimate from pitch-class weights."""
    vec = [weights.get(pc, 0.0) for pc in range(12)]
    if not any(vec):
        return "-"

    def corr(a: list[float], b: list[float]) -> float:
        ma, mb = sum(a) / 12, sum(b) / 12
        num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
        den = (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5
        return num / den if den else 0.0

    best = max(
        ((corr(vec, prof[-r:] + prof[:-r]), r, mode) for r in range(12) for prof, mode in ((_MAJOR, "major"), (_MINOR, "minor"))),
        key=lambda t: t[0],
    )
    _, root, mode = best
    return f"{pitch_class_name(root, flats=root in (5, 10, 3, 8, 1))} {mode}"


KEY_NAMES_MAJOR = {
    -7: "Cb", -6: "Gb", -5: "Db", -4: "Ab", -3: "Eb", -2: "Bb", -1: "F", 0: "C",
    1: "G", 2: "D", 3: "A", 4: "E", 5: "B", 6: "F#", 7: "C#",
}
KEY_NAMES_MINOR = {
    -7: "Ab", -6: "Eb", -5: "Bb", -4: "F", -3: "C", -2: "G", -1: "D", 0: "A",
    1: "E", 2: "B", 3: "F#", 4: "C#", 5: "G#", 6: "D#", 7: "A#",
}


def key_signature_name(accidentals: int, mode: str) -> str:
    table = KEY_NAMES_MINOR if mode.lower() == "minor" else KEY_NAMES_MAJOR
    return f"{table.get(accidentals, '?')} {mode.lower()}"


def transpose_key_signature(accidentals: int, semitones: int) -> int:
    """New key-signature accidental count after transposing by semitones."""
    shifted = accidentals + (semitones * 7) % 12
    while shifted > 6:
        shifted -= 12
    while shifted < -6:
        shifted += 12
    return shifted
