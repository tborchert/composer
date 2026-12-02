"""Command line interface: ``uv run gpx <command> ...``."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import history
from .container import read_gpx, write_gpx
from .song import Song, parse_ranges


def _bars(song: Song, args) -> list[int] | None:
    if getattr(args, "sections", None):
        return song.section_bars(*parse_ranges(args.sections))
    if getattr(args, "bars", None):
        return parse_ranges(args.bars, song.bar_count)
    return None


def _tracks(song: Song, spec: str | None) -> list | None:
    if not spec:
        return None
    return [song.track(p.strip()).index for p in spec.split(",") if p.strip()]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "track"


def _json(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False, default=str)


def cmd_info(song: Song, args) -> None:
    print(song.summary())


def cmd_tracks(song: Song, args) -> None:
    for tr in song.tracks:
        print(tr.describe())


def cmd_sections(song: Song, args) -> None:
    for s in song.sections():
        print(f"S{s['section']}: bars {s['start']}-{s['end']}  {s['text'] or s['letter']}")


def cmd_show(song: Song, args) -> None:
    tracks = _tracks(song, args.track) or [t.index for t in song.tracks]
    bars = _bars(song, args)
    for k, t in enumerate(tracks):
        if k:
            print()
        print(song.format_track(t, bars, skip_empty=not args.show_empty))


def cmd_harmony(song: Song, args) -> None:
    rows = song.harmony(_bars(song, args), _tracks(song, args.track), per=args.per)
    sec_starts = {s["start"]: s for s in song.sections()}
    for row in rows:
        if row["bar"] in sec_starts:
            s = sec_starts[row["bar"]]
            print(f"-- S{s['section']} {s['text'] or s['letter']}")
        print(f"bar {row['bar']:>3}: " + " | ".join(f"{c:<8}" for c in row["chords"]).rstrip())


def cmd_stats(song: Song, args) -> None:
    tracks = _tracks(song, args.track) or [t.index for t in song.tracks]
    print(_json([song.track_stats(t) for t in tracks]))


def cmd_lyrics(song: Song, args) -> None:
    for tr in song.tracks if not args.track else [song.track(args.track)]:
        text = song.lyrics(tr.index)
        if text:
            print(f"# {tr.name}\n{text}")


def cmd_json(song: Song, args) -> None:
    out = _json(song.to_dict(_tracks(song, args.track), _bars(song, args)))
    if args.output:
        Path(args.output).write_text(out)
        print(f"wrote {args.output}")
    else:
        print(out)


def cmd_extract(song: Song, args) -> None:
    out = Path(args.output or Path(args.file).stem)
    (out / "tracks").mkdir(parents=True, exist_ok=True)
    (out / "summary.md").write_text(song.summary() + "\n")
    written = ["summary.md"]
    for tr in song.tracks:
        name = f"tracks/{tr.index:02d}-{_slug(tr.name)}.txt"
        (out / name).write_text(song.format_track(tr) + "\n")
        written.append(name)
    lines = []
    sec_starts = {s["start"]: s for s in song.sections()}
    for row in song.harmony(per="half"):
        if row["bar"] in sec_starts:
            s = sec_starts[row["bar"]]
            lines.append(f"-- S{s['section']} {s['text'] or s['letter']}")
        lines.append(f"bar {row['bar']:>3}: " + " | ".join(row["chords"]))
    (out / "harmony.txt").write_text("# Guessed chords per half bar (all pitched tracks, sounding pitch)\n" + "\n".join(lines) + "\n")
    written.append("harmony.txt")
    (out / "stats.json").write_text(_json([song.track_stats(t) for t in song.tracks]) + "\n")
    written.append("stats.json")
    lyrics = "\n\n".join(f"# {t.name}\n{song.lyrics(t.index)}" for t in song.tracks if song.lyrics(t.index))
    if lyrics:
        (out / "lyrics.txt").write_text(lyrics + "\n")
        written.append("lyrics.txt")
    (out / "song.json").write_text(json.dumps(song.to_dict(), ensure_ascii=False, separators=(",", ":"), default=str) + "\n")
    written.append("song.json")
    print(f"extracted to {out}/: " + ", ".join(written))


def cmd_arrange(song: Song, args) -> None:
    bars = _bars(song, args)
    if args.tracks:
        song.select_tracks(_tracks(song, args.tracks))
    if bars:
        song.rearrange_bars(bars, keep_repeats=args.keep_repeats)
    if args.transpose:
        song.transpose(args.transpose)
    if args.tempo:
        song.set_tempo(args.tempo)
    if args.tempo_scale:
        song.scale_tempo(args.tempo_scale)
    if args.title:
        song.title = args.title
    path = song.save(args.output, message=f"gpx arrange {Path(args.file).name}")
    for w in song.warnings:
        print(f"warning: {w}", file=sys.stderr)
    print(f"wrote {path} ({song.bar_count} bars, tracks: {', '.join(t.name for t in song.tracks)})")


def cmd_unpack(args) -> None:
    files = read_gpx(Path(args.file).read_bytes())
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (out / name).write_bytes(data)
    (out / ".order").write_text("\n".join(files) + "\n")
    print(f"unpacked {len(files)} files to {out}/: {', '.join(files)}")


def cmd_pack(args) -> None:
    src = Path(args.directory)
    order_file = src / ".order"
    names = order_file.read_text().split() if order_file.exists() else sorted(p.name for p in src.iterdir() if p.is_file() and not p.name.startswith("."))
    files = {name: (src / name).read_bytes() for name in names}
    if "score.gpif" not in files:
        sys.exit("directory has no score.gpif")
    Song(files)  # validate that the XML parses
    history.snapshot_existing(args.output)
    Path(args.output).write_bytes(write_gpx(files))
    history.record(args.output, f"gpx pack {src.name}")
    print(f"packed {len(files)} files into {args.output}")


def cmd_history(args) -> None:
    entries = history.versions(args.file)
    if not entries:
        print(f"no history for {args.file} (it is recorded when the file is saved by gpx-composer)")
        return
    current = Path(args.file).read_bytes() if Path(args.file).exists() else None
    current_version = None
    for e in entries:
        vfile = history.history_dir(args.file) / f"v{e['version']:04d}{Path(args.file).suffix}"
        if current is not None and vfile.exists() and vfile.read_bytes() == current:
            current_version = e["version"]
    for e in entries:
        here = "  <- current" if e["version"] == current_version else ""
        print(f"v{e['version']:04d}  {e['time']}  {e['message']}{here}")
        for op in e.get("operations", []):
            print(f"         {op}")
    print(f"(stored in {history.history_dir(args.file)})")


def cmd_revert(args) -> None:
    entry = history.revert(args.file, args.version)
    print(f"restored v{args.version:04d} of {args.file} (recorded as v{entry['version']:04d}; `gpx history` lists all versions)")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="gpx", description="Inspect, analyse and rearrange Guitar Pro 6 .gpx files. Bars, tracks, strings are 1-based.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, func, help: str, file: bool = True) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help, description=help)
        if file:
            sp.add_argument("file", help=".gpx file")
        sp.set_defaults(func=func)
        return sp

    def bar_opts(sp):
        g = sp.add_mutually_exclusive_group()
        g.add_argument("-b", "--bars", help="bar numbers/ranges, e.g. 1-8,17-24")
        g.add_argument("-s", "--sections", help="section numbers from `gpx sections`, e.g. 1,2,3,3")

    add("info", cmd_info, "overview: metadata, tempo, key, tracks, sections")
    add("tracks", cmd_tracks, "list tracks with instrument, tuning, capo")
    add("sections", cmd_sections, "list rehearsal sections with bar ranges")

    sp = add("show", cmd_show, "print tracks in compact text notation")
    sp.add_argument("-t", "--track", help="track number(s) or name(s), comma separated (default: all)")
    bar_opts(sp)
    sp.add_argument("--show-empty", action="store_true", help="print empty bars individually")

    sp = add("harmony", cmd_harmony, "guess chords per bar from the sounding notes")
    sp.add_argument("-t", "--track", help="tracks to include (default: all pitched)")
    bar_opts(sp)
    sp.add_argument("--per", choices=["beat", "half", "bar"], default="half")

    sp = add("stats", cmd_stats, "per-track statistics as JSON (range, techniques, drums...)")
    sp.add_argument("-t", "--track")

    sp = add("lyrics", cmd_lyrics, "print lyrics")
    sp.add_argument("-t", "--track")

    sp = add("json", cmd_json, "dump the score as JSON")
    sp.add_argument("-t", "--track")
    bar_opts(sp)
    sp.add_argument("-o", "--output")

    sp = add("extract", cmd_extract, "write summary.md, tracks/*.txt, harmony.txt, stats.json, lyrics.txt, song.json")
    sp.add_argument("-o", "--output", help="output directory (default: file name)")

    sp = add("arrange", cmd_arrange, "write a new .gpx with selected tracks/bars, transposed, retimed")
    sp.add_argument("-o", "--output", required=True)
    sp.add_argument("--tracks", help="tracks to keep, in the new order (numbers or names)")
    bar_opts(sp)
    sp.add_argument("--transpose", type=int, help="semitones (drums untouched)")
    sp.add_argument("--tempo", type=float, help="set one tempo (bpm) for the whole song")
    sp.add_argument("--tempo-scale", type=float, help="multiply all tempos, e.g. 0.8")
    sp.add_argument("--title")
    sp.add_argument("--keep-repeats", action="store_true", help="keep repeat signs/endings/jumps when reordering bars")

    sp = add("unpack", lambda a: cmd_unpack(a), "dump the raw container files (score.gpif XML etc.)")
    sp.add_argument("output", help="directory")
    sp = add("pack", lambda a: cmd_pack(a), "build a .gpx from an unpacked directory", file=False)
    sp.add_argument("directory")
    sp.add_argument("output")

    add("history", lambda a: cmd_history(a), "list saved versions of a file and the edits behind each")
    sp = add("revert", lambda a: cmd_revert(a), "restore a saved version (the restore is itself a new version)")
    sp.add_argument("version", type=lambda v: int(v.lstrip("vV")), help="version number, e.g. 3 or v0003")

    args = p.parse_args(argv)
    if args.cmd in ("unpack", "pack", "history", "revert"):
        args.func(args)
        return
    song = Song.load(args.file)
    try:
        args.func(song, args)
    except BrokenPipeError:
        pass


if __name__ == "__main__":
    main()
