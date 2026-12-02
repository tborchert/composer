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
def test_saved_bars_and_voices_are_never_shared(song, tmp_path):
    """Guitar Pro (and alphaTab) need one Bar per staff slot and one Voice per
    bar; copy_bars and repeated sections must not share them."""
    from lxml import etree

    song.copy_bars("17-20", dst_bar=21, track="Bass")
    song.rearrange_bars("1-24,17-24")
    before = song.to_dict()
    out = song.save(tmp_path / "out.gpx")
    again = Song.load(out)
    assert again.to_dict() == before
    root = etree.fromstring(again.files["score.gpif"])
    bar_ids = [b for mb in root.iter("MasterBar") for b in mb.findtext("Bars").split()]
    assert len(bar_ids) == len(set(bar_ids))
    voice_ids = [v for bar in root.find("Bars") for v in bar.findtext("Voices").split() if v != "-1"]
    assert len(voice_ids) == len(set(voice_ids))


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
def test_workspace_session(tmp_path):
    from gpx_composer import Workspace, WorkspaceError

    ws = Workspace.create(EXAMPLE, tmp_path / "ws")
    assert (tmp_path / "ws" / "tracks" / "03-bass.txt").exists()
    start = ws.log()[0]["rev"]
    with ws.edit("Remove shaker") as song:
        song.remove_tracks(["Shaker"])
    with ws.edit("Down a tone") as song:
        song.transpose(-2)
    with pytest.raises(ValueError):
        with ws.edit("Broken bar") as song:
            song.set_bar(1, 1, "1:C4 4:D4")
    log = ws.log()
    assert [e["message"] for e in log[:2]] == ["Down a tone", "Remove shaker"]
    assert "remove_tracks(['Shaker'])" in log[1]["details"]
    assert "+- Key signature: Bb major" in ws.diff()
    assert len(Song.load(ws.path).tracks) == 5
    ws.undo()  # back to before the transpose, as a new step
    assert Song.load(ws.path).key_signature()[0] == 0
    ws.revert(start)
    assert len(Song.load(ws.path).tracks) == 6
    assert [e["message"] for e in ws.log()][:2] == [f"Revert to {start} (Extract {EXAMPLE.name})", "Undo 1 change(s)"]
    out = ws.build(tmp_path / "final.gpx")
    assert Song.load(out).to_dict() == Song.load(EXAMPLE).to_dict()
    with pytest.raises(WorkspaceError):
        ws.build(out)  # never overwrites without force
    with pytest.raises(WorkspaceError):
        Workspace.create(EXAMPLE, ws.path)  # never clobbers a workspace


# ----------------------------------------------------------------- viewer


@needs_example
def test_viewer_server(tmp_path):
    import json
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from gpx_composer import Workspace, read_gpx
    from gpx_composer.server import ScoreSource, _handler

    ws = Workspace.create(EXAMPLE, tmp_path / "ws")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(ScoreSource(ws.path)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    get = lambda path: urllib.request.urlopen(base + path).read()  # noqa: E731
    try:
        assert b"alphaTab" in get("/")
        state = json.loads(get("/api/state"))
        assert state["kind"] == "workspace" and state["head"]["message"].startswith("Extract")
        first = state["head"]["rev"]
        assert len(Song(read_gpx(get("/score.gpx"))).tracks) == 6
        with ws.edit("Remove shaker") as song:
            song.remove_tracks(["Shaker"])
        new_state = json.loads(get("/api/state"))
        assert new_state["version"] != state["version"] and new_state["head"]["message"] == "Remove shaker"
        assert len(Song(read_gpx(get("/score.gpx"))).tracks) == 5
        assert len(Song(read_gpx(get(f"/score.gpx?rev={first}"))).tracks) == 6
        with pytest.raises(urllib.error.HTTPError):
            get("/score.gpx?rev=nope")
        assert not list(tmp_path.glob("**/*.gpx")), "serving must not write .gpx files"
    finally:
        httpd.shutdown()
