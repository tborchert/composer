"""Command line interface: ``uv run gpx <command> ...``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .song import Song, parse_ranges
from .workspace import Workspace, WorkspaceError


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


def cmd_extract(args) -> None:
    ws = Workspace.create(args.file, args.output)
    print(f"workspace {ws.path}/ created from {Path(args.file).name} (history: `gpx log {ws.path}`)")
    print(f"read {ws.path}/summary.md first; tracks are in {ws.path}/tracks/")


def _edit_args(sp) -> None:
    sp.add_argument("--tracks", help="tracks to keep, in the new order (numbers or names)")
    g = sp.add_mutually_exclusive_group()
    g.add_argument("-b", "--bars", help="new bar order from current bar numbers, e.g. 1-8,17-24,17-24")
    g.add_argument("-s", "--sections", help="new order from current section numbers, e.g. 1,2,3,3")
    sp.add_argument("--transpose", type=int, help="semitones (drums untouched)")
    sp.add_argument("--tempo", type=float, help="set one tempo (bpm) for the whole song")
    sp.add_argument("--tempo-scale", type=float, help="multiply all tempos, e.g. 0.8")
    sp.add_argument("--title")
    sp.add_argument("--keep-repeats", action="store_true", help="keep repeat signs/endings/jumps when reordering bars")


def _report(rev: str | None, ws: Workspace, song: Song | None = None) -> None:
    if song is not None:
        for w in song.warnings:
            print(f"warning: {w}", file=sys.stderr)
    print(f"recorded {rev} in {ws.path}" if rev else "nothing changed")


def cmd_edit(args) -> None:
    ws = Workspace(args.workspace)
    with ws.edit(args.message) as song:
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
    _report(ws.last_rev, ws, song)


def cmd_set(args) -> None:
    ws = Workspace(args.workspace)
    message = args.message or f"Set {args.track} bar {args.bar}"
    with ws.edit(message) as song:
        song.set_bars(args.track, args.bar, args.notation, staff=args.staff, voice=args.voice)
    _report(ws.last_rev, ws, song)


def cmd_log(args) -> None:
    ws = Workspace(args.workspace)
    for e in ws.log():
        print(f"{e['rev']}  {e['date']}  {e['message']}")
        if args.verbose and e["details"]:
            for line in e["details"].splitlines():
                print(f"           {line}")


def cmd_diff(args) -> None:
    print(Workspace(args.workspace).diff(args.rev, args.to, raw=args.raw))


def cmd_undo(args) -> None:
    ws = Workspace(args.workspace)
    _report(ws.undo(args.steps), ws)


def cmd_revert(args) -> None:
    ws = Workspace(args.workspace)
    _report(ws.revert(args.rev), ws)


def cmd_commit(args) -> None:
    ws = Workspace(args.workspace)
    _report(ws.commit_manual(args.message), ws)


def cmd_serve(args) -> None:
    from .server import serve

    serve(args.target, port=args.port, open_browser=args.open)


def cmd_build(args) -> None:
    ws = Workspace(args.workspace)
    out = ws.build(args.output, force=args.force)
    head = ws.log()[0]
    print(f"wrote {out} from {ws.path} at {head['rev']} ({head['message']})")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="gpx", description="Inspect, analyse and rearrange Guitar Pro 6 .gpx files. Bars, tracks, strings are 1-based.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, func, help: str, file: bool = True) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help, description=help)
        if file:
            sp.add_argument("file", help=".gpx file or workspace directory")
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

    def ws_cmd(name: str, func, help: str) -> argparse.ArgumentParser:
        sp = add(name, lambda a: func(a), help, file=False)
        sp.add_argument("workspace", help="workspace directory (from `gpx extract`)")
        sp.set_defaults(workspace_cmd=True)
        return sp

    sp = add("extract", lambda a: cmd_extract(a), "start a session: create a workspace (raw score + readable views + history)")
    sp.set_defaults(workspace_cmd=True)
    sp.add_argument("-o", "--output", help="workspace directory (default: work/<file name>)")

    sp = ws_cmd("edit", cmd_edit, "change tracks, bar order, key or tempo; recorded as one step")
    sp.add_argument("-m", "--message", required=True, help="what this change is, for the history")
    _edit_args(sp)

    sp = ws_cmd("set", cmd_set, "write notes into bars (compact notation, bars separated by |); one step")
    sp.add_argument("-t", "--track", required=True)
    sp.add_argument("-b", "--bar", type=int, required=True, help="first bar to write")
    sp.add_argument("--staff", type=int, default=1)
    sp.add_argument("--voice", type=int, default=1)
    sp.add_argument("-m", "--message")
    sp.add_argument("notation")

    sp = ws_cmd("log", cmd_log, "list the recorded steps of a session, newest first")
    sp.add_argument("-v", "--verbose", action="store_true", help="show the operations behind each step")
    sp = ws_cmd("diff", cmd_diff, "show what changed (readable views) between two steps")
    sp.add_argument("rev", nargs="?", default="HEAD~1", help="from (default: the step before the last)")
    sp.add_argument("to", nargs="?", default="HEAD", help="to (default: current)")
    sp.add_argument("--raw", action="store_true", help="also diff the raw score files")
    sp = ws_cmd("undo", cmd_undo, "go back N steps (recorded as a new step, so it can be undone)")
    sp.add_argument("steps", nargs="?", type=int, default=1)
    sp = ws_cmd("revert", cmd_revert, "restore the state of any step from `gpx log` (recorded as a new step)")
    sp.add_argument("rev")
    sp = ws_cmd("commit", cmd_commit, "record hand edits made to container/ files as a step")
    sp.add_argument("-m", "--message", required=True)
    sp = add("serve", lambda a: cmd_serve(a), "open a web page that shows and plays the score (live-updates as steps are recorded)", file=False)
    sp.set_defaults(workspace_cmd=True)
    sp.add_argument("target", nargs="?", help="workspace or .gpx file (default: most recently changed workspace in work/)")
    sp.add_argument("-p", "--port", type=int, default=8765)
    sp.add_argument("--open", action="store_true", help="open it in the default browser")

    sp = ws_cmd("build", cmd_build, "end a session: write the current state as a new .gpx")
    sp.add_argument("-o", "--output", required=True)
    sp.add_argument("--force", action="store_true", help="overwrite an existing file")

    args = p.parse_args(argv)
    try:
        if getattr(args, "workspace_cmd", False):
            args.func(args)
        else:
            args.func(Song.load(args.file), args)
    except (WorkspaceError, ValueError, KeyError, IndexError) as e:
        sys.exit(f"error: {e}")
    except BrokenPipeError:
        pass


if __name__ == "__main__":
    main()
