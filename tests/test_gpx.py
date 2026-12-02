import os
import random
from collections import Counter
from pathlib import Path

import pytest

from gpx_composer import Song, parse_ranges
from gpx_composer.container import bcfs_read, bcfs_write, bcfz_compress, bcfz_decompress
from gpx_composer import music

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "The Rolling Stones - You Cant Always Get What You Want.gpx"
needs_example = pytest.mark.skipif(not EXAMPLE.exists(), reason="example .gpx not present")


# ------------------------------------------------------------- container


@pytest.mark.parametrize(
    "data",
    [b"", b"a", b"abcabcabcabcabc" * 50, bytes(random.Random(1).randrange(256) for _ in range(5000)), os.urandom(70000) * 2],
)
def test_bcfz_roundtrip(data):
    assert bcfz_decompress(bcfz_compress(data)) == data


def test_bcfs_roundtrip():
    files = {"score.gpif": b"<GPIF/>" * 3000, "misc.xml": b"<MISC/>", "empty": b""}
    assert bcfs_read(bcfs_write(files)) == files


# --------------------------------------------------------------- helpers


def test_parse_ranges():
    assert parse_ranges("1-3,7,5-4") == [1, 2, 3, 7, 5, 4]
    with pytest.raises(ValueError):
        parse_ranges("1-20", limit=10)


def test_pitch_and_duration():
    assert music.parse_pitch("C4") == 60
    assert music.parse_pitch("Bb2") == 46
    assert music.pitch_name(61) == "C#4"
    assert music.parse_duration("8.") == ("Eighth", 1, None)
    assert music.parse_duration("8t3") == ("Eighth", 0, (3, 2))
    assert music.rhythm_ticks("Eighth", 0, (3, 2)) == 320
    assert music.transpose_key_signature(0, -2) == -2  # C -> Bb


def test_chord_guess():
    assert music.guess_chord({0: 1, 4: 1, 7: 1}, bass=48) == "C"
    assert music.guess_chord({9: 1, 0: 1, 4: 1}, bass=57) == "Am"
    assert music.guess_chord({7: 1, 11: 1, 2: 1, 5: 1}, bass=43) == "G7"


# ------------------------------------------------------------ the score


@pytest.fixture(scope="module")
def song_bytes():
    return EXAMPLE.read_bytes()


@pytest.fixture
def song(tmp_path, song_bytes):
    p = tmp_path / "in.gpx"
    p.write_bytes(song_bytes)
    return Song.load(p)


@needs_example
def test_reads_example(song):
    assert song.title == "You Can't Always Get What You Want"
    assert [t.name for t in song.tracks][:3] == ["Steel Guitar", "Distortion Guitar", "Bass"]
    piano = song.track("piano")
    assert piano.staves == 2 and piano.kind == "pitched"
    steel = song.track(1)
    assert steel.capo == 5 and steel.tuning_names() == ["D2", "G2", "D3", "G3", "B3", "D4"]
    assert song.track("drum").kind == "drums"
    assert song.sections()[0]["text"].endswith("Intro")
    assert song.harmony([17], per="bar")[0]["chords"][0].startswith("C")
    assert not song.warnings


@needs_example
def test_save_roundtrip_keeps_music(song, tmp_path):
    before = song.to_dict()
    song.save(tmp_path / "out.gpx")
    again = Song.load(tmp_path / "out.gpx")
    assert again.to_dict() == before
    assert set(again.files) == set(song.files)


@needs_example
def test_arrangement(song, tmp_path):
    song.select_tracks(["Steel", "Bass", "Drum"])
    song.rearrange_bars(song.section_bars(1, 6))  # intro + a chorus at 90 bpm
    assert song.bar_count == 16
    assert [t["bpm"] for t in song.tempo_map()] == [85, 90]
    song.save(tmp_path / "arr.gpx")
    out = Song.load(tmp_path / "arr.gpx")
    assert [t.name for t in out.tracks] == ["Steel Guitar", "Bass", "Drumkit"]
    assert out.files["misc.xml"].count(b"<PreferredTrackCount>3<") == 1
    assert out.bar_count == 16 and out.sections()[1]["start"] == 9


@needs_example
def test_transpose_shifts_every_pitch(song):
    bars = list(range(17, 25))
    before = Counter(n["pitch"] for *_, n in song.iter_notes("Steel", bars))
    drums_before = list(song.iter_notes("Drum", bars))
    warnings = song.transpose(3)
    assert not [w for w in warnings if w.startswith("Steel")]
    after = Counter(n["pitch"] for *_, n in song.iter_notes("Steel", bars))
    assert after == Counter({p + 3: c for p, c in before.items()})
    assert list(song.iter_notes("Drum", bars)) == drums_before
    assert song.key_signature(1)[0] == -3  # C -> Eb


@needs_example
def test_set_bar_and_duplicate(song, tmp_path):
    n = song.duplicate_track("Steel", "Lead", empty=True)
    assert n == 2 and song.bar_is_empty("Lead", 1)
    song.set_bar("Lead", 1, "4:G4@1/0 8:A4 8:B4~ 2:~B4{vib}")
    song.set_bar("Drum", 1, "8:kick,hh 8:hh 8:snare,hh 8:hh 4:kick,hh 4:snare,hh-open!ff")
    with pytest.raises(ValueError, match="holds 4 quarter"):
        song.set_bar("Lead", 2, "1:C4 4:D4")
    with pytest.raises(ValueError, match="sounds"):
        song.set_bar("Lead", 2, "1:C4@1/0")  # string 1 open with capo 5 is G4
    song.save(tmp_path / "lead.gpx")
    out = Song.load(tmp_path / "lead.gpx")
    assert out.format_bar("Lead", 1) == ["v1: 4:G4@1/0!mf 8:A4@1/2 8:B4@1/4~ 2:~B4@1/4{vib}"]
    assert out.format_bar("Drum", 1)[0].endswith("4:snare,hh-open!ff")
    assert out.track_stats("Steel")["notes"] == song.track_stats("Steel")["notes"]


# --------------------------------------------------------------- history


@needs_example
def test_undo_and_atomic_edits(song):
    before = song.to_dict()
    song.transpose(2)
    song.set_tempo(100)
    with pytest.raises(ValueError):
        song.set_bar(1, 1, "1:C4 4:D4")  # failed edits change nothing
    assert song.log == ["transpose(2)", "set_tempo(100)"]
    assert song.undo(2) == ["set_tempo(100)", "transpose(2)"]
    assert song.to_dict() == before and song.log == []


@needs_example
def test_versioned_saves_and_revert(song, tmp_path):
    from gpx_composer import history

    target = tmp_path / "in.gpx"  # the file the song was loaded from
    original = target.read_bytes()
    song.remove_tracks(["Shaker"])
    song.save(target)
    song.rename_track(1, "Acoustic")
    song.save(target, message="renamed")
    log = history.versions(target)
    assert [e["version"] for e in log] == [0, 1, 2]
    assert log[1]["operations"] == ["remove_tracks(['Shaker'])"]
    assert log[2]["message"] == "renamed"
    history.revert(target, 0)
    assert target.read_bytes() == original
    assert history.versions(target)[-1]["message"] == "revert to v0000"
