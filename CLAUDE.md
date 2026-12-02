# gpx-composer: working with Guitar Pro files

This project reads, analyses, rearranges and writes **Guitar Pro 6 `.gpx`**
files (tablature/score files: tracks = instruments). It is *not* for GPS
`.gpx` files. Guitar Pro 7/8 `.gp` files are not supported (Guitar Pro 7/8
can open the `.gpx` files written here).

Run everything through uv: `uv run gpx ...` or `uv run python script.py`.

## Conventions (important)

- **Everything is 1-based**: bars, tracks, sections, staves, voices, strings.
- **String 1 is the highest-pitched string** (as in tab). Frets are relative
  to the capo, exactly as written in the tab.
- **Pitches are sounding pitches** in scientific notation (C4 = middle C =
  MIDI 60), *including* the capo. A guitar in open G with capo 5 playing an
  open "G shape" sounds as C. Guitar Pro chord labels (`[Gadd9]`) are the
  shape names, i.e. relative to the capo.
- Tracks can be referred to by number or by (part of) their name: `bass`,
  `"Steel"`, `3`.
- **Work in a session** (see below): extract the `.gpx` into a workspace
  once, make every change there (each change is recorded and revertable),
  and write a new `.gpx` only at the end, when the user asks for it.
  Original `.gpx` files are never modified.

## Sessions: extract → edit → build

```bash
uv run gpx extract "song.gpx" -o work/song     # start: creates the workspace
...                                            # questions and edits, below
uv run gpx build work/song -o output/song-arranged.gpx   # end: new .gpx
```

A workspace (`work/<name>/`, git-ignored by this repo) contains:

- `summary.md` — read this first: metadata, tempo map, key, tracks with
  ranges, numbered sections.
- `tracks/NN-name.txt` — every bar of every track in compact notation;
  read with line ranges/grep rather than whole.
- `harmony.txt` (guessed chords per half bar), `stats.json` (ranges,
  techniques, drum usage, key guess per track), `lyrics.txt`.
- `container/` — the score's raw files; this is what edits change and what
  `build` packs. The files above are **views regenerated after every
  change**: never edit them by hand.
- its own git history: **one commit per change**.

If a workspace for the song already exists, continue in it (check
`gpx log`) rather than extracting again.

## Viewing and playing the score

`uv run gpx serve [work/song] [--port 8765] [--open]` serves a local web page
(http://127.0.0.1:8765/) that renders the score (notation/tab) and plays it,
using alphaTab loaded from the jsDelivr CDN (needs internet). Without a path
it serves the most recently changed workspace in `work/`; it also accepts a
plain `.gpx` file.

- It shows the workspace's **current state, built in memory**: no `.gpx`
  is written. It refreshes by itself within ~2 s of each recorded step (or
  when playback stops, if it is playing).
- The sidebar has track show/hide, mute and solo, and the session history:
  clicking a step shows the score as of that step (read-only), "Back to
  current" returns to live.
- Player: play/pause (space), stop, seek, loop, metronome, count-in, speed,
  score/tab view, page/horizontal layout, zoom.
- In the Claude desktop app, start it in the preview pane with the
  `score-viewer` configuration in `.claude/launch.json` (serves the latest
  workspace). Offer it when a session starts, and suggest it after changes
  the user will want to hear.
- The server reads the page at start-up: restart it after changing
  `web/index.html`.

## Answering questions about a song

Every read command takes a workspace or a `.gpx` file; in a session use the
workspace so answers reflect the current state.

| Question | Command |
|---|---|
| what's in it / structure | `gpx info work/song`, `gpx sections work/song` |
| what does a part play | `gpx show work/song -t bass -b 17-24` or `-s 3` (section 3) |
| chords / progression | `gpx harmony work/song -s 3 [--per beat\|half\|bar] [-t steel,piano]` |
| range, techniques, drum usage, key guess | `gpx stats work/song [-t drum]` |
| lyrics | `gpx lyrics work/song` |
| anything programmatic | `gpx json work/song -t 2 -b 1-8`, or `Song.load("work/song")` |

`harmony` is a heuristic chord guess from all sounding pitched notes; say so
when reporting it and cross-check with `show` for anything subtle.

## Compact notation (output of `show`, input of `set_bar`)

```
bar 17  4/4  [C: Chorus]  tempo=90
  v1: 4:G4@1/0,E4@2/0,C3@5/0[Gadd9]"can't"!f 8.:A4@1/2 16:r 8t3:C5@1/5~ ...
```

- One token per beat: `DURATION:NOTES`. Voices are `v1..v4`; two-staff
  instruments (piano) show `s1v1` (treble), `s2v1` (bass).
- Durations: `1 2 4 8 16 32 64` (whole … 64th), dots `4.` `8..`,
  tuplets `8t3` (triplet), `16t5`, explicit ratio `16t7/8`. `g` prefix =
  grace note (takes no time), e.g. `g16:D4`.
- Notes, comma-separated in a chord:
  - stringed: `PITCH@STRING/FRET` (e.g. `D4@2/3`); when writing you may give
    just `PITCH` (string/fret chosen automatically) or just `@STRING/FRET`.
  - keys and other pitched: `C#5`, `Bb3`.
  - drum kit: `kick snare snare-rim snare-side hh hh-half hh-open hh-pedal
    crash crash-high splash ride ride-edge ride-bell china tom-floor tom-low
    tom-mid tom-high tom-very-high cowbell…`, or raw `dE.V`. Other
    percussion is named after its instrument (`shkr`). `d?` = note with no
    instrument assigned in the file.
  - rest: `r` (whole token `4:r`).
- Note marks: `X~` ties into the next note, `~X` is tied from the previous
  one; flags in braces `{pm,acc}`: `pm` palm mute, `x` dead, `acc`
  accent, `hacc` heavy accent, `stac`, `ghost`, `lr` let ring, `vib`,
  `h`/`hd` hammer-on/pull-off start/end. Read-only flags you may see:
  `sl` slide, `bend`, `harm`, `tap`.
- Beat extras: `[Chord]` diagram name, `"lyric"`, `!mf` dynamic
  (`ppp pp p mp mf f ff fff`, shown only when it changes).

## Making changes (always in the workspace)

Each command or `edit` block below is **one recorded step**. Give every step
a message that says what changed musically and why ("Bass doubles the
chorus riff an octave down"), and keep steps small enough that the user can
go back to any of them. After a step, tell the user what changed and its
rev; check the result with `gpx diff work/song` or `gpx show`.

Bar and section numbers always refer to the workspace's *current* state
(after earlier steps); re-check `summary.md` or `gpx sections` after
reordering.

From the CLI:

```bash
uv run gpx edit work/song -m "Short form: intro, chorus x2, outro" -s 1,3,3,21
uv run gpx edit work/song -m "Steel, bass and drums only" --tracks steel,bass,drum
uv run gpx edit work/song -m "Down a tone for the singer" --transpose -2   # also --tempo, --tempo-scale, --title
uv run gpx set  work/song -t Lead -b 1 -m "Lead intro phrase" "4:D5 8:C5 8:Bb4~ 2:~Bb4 | 1:G4{lr}"
```

From Python (see `examples/arrange.py`) — everything inside one `edit`
block is one step; if the block raises, nothing is recorded:

```python
from gpx_composer import Workspace
ws = Workspace("work/song")
with ws.edit("Add a lead track with an intro melody") as song:
    lead = song.duplicate_track("Steel", "Lead", empty=True)  # returns its track number
    song.set_bars(lead, 1, "4:G4 8:A4 8:B4~ 2:~B4{vib} | 1:G4")
print(ws.last_rev, song.warnings)
```

Editing API on `song` (inside `ws.edit`):

```python
song.sections()                       # [{'section':1,'start':1,'end':8,'text':'A: Intro',...}]
song.select_tracks(["Steel", "Bass", "Drum"])   # keep + reorder
song.remove_tracks(["Shaker"])
song.rearrange_bars(song.section_bars(1, 2, 3, 3) + [None])  # None = empty bar
song.rearrange_bars("1-8,17-24,17-24")           # or a range string
song.transpose(-2, tracks=None, bars=None)       # drums untouched; returns warnings
song.duplicate_track("Steel", "Lead", empty=True)
song.set_bar("Lead", 1, "4:G4 8:A4 8:B4~ 2:~B4{vib}")      # voice 1, staff 1
song.set_bar("Piano", 3, "1:C3,G3", staff=2)
song.set_bars("Drum", 5, "8:kick,hh 8:hh 8:snare,hh 8:hh 2:r | 1:crash,kick")
song.copy_bars("17-24", dst_bar=33, track="Bass")         # or src_track=...
song.clear_bars("Distortion", "1-16")
song.set_tempo(100); song.set_tempo(110, bar=33); song.scale_tempo(0.9)
song.rename_track(1, "Acoustic"); song.title = "My version"
song.undo()                           # take back the last call within this block
```

Reading API: `song.tracks`, `song.track(ref)`, `song.bar_count`,
`song.time_signature(bar)`, `song.tempo_map()`, `song.bar_content(track, bar)`
(→ `[staff][voice] -> [beat dicts]`, times in ticks, 960 per quarter),
`song.iter_notes(track, bars)`, `song.format_track(track, bars)`,
`song.harmony(...)`, `song.track_stats(track)`, `song.to_dict()`.

Rules that keep files valid:

- `set_bar` requires each voice to fill the bar exactly (pad with rests) or
  pass `allow_incomplete=True`. It checks that `PITCH@STRING/FRET` agree
  (remember the capo).
- New notes need an existing track of the right kind; to add an instrument,
  `duplicate_track(..., empty=True)` a similar one (sound settings are
  copied) and write into it.
- Guitar Pro shares identical bars/beats/notes by id. The library copies on
  write, so editing one bar never changes another. Hand-editing
  `container/score.gpif` is a last resort; record it with
  `gpx commit work/song -m MESSAGE` (it is validated and views regenerated).

## History and reverting

```bash
uv run gpx log work/song [-v]        # steps, newest first (-v: operations + warnings)
uv run gpx diff work/song [REV [REV]] # what changed, as diffs of the readable views
uv run gpx undo work/song [N]        # back N steps
uv run gpx revert work/song REV      # back to the state at any step from the log
```

- History is never rewritten: `undo` and `revert` restore an earlier state
  and record that as a new step, so they can themselves be undone, and every
  state of the session stays reachable. Don't use other git commands
  (reset, rebase, amend) in a workspace.
- `gpx revert work/song HEAD` discards uncommitted hand edits.
- When the user asks to go back, show `gpx log` and confirm which step they
  mean if it's ambiguous.

## Ending a session

Only when the user asks for the result: `uv run gpx build work/song -o
output/<name>.gpx`. It refuses to overwrite an existing file (`--force`
only if the user explicitly wants that). Verify with `gpx info` on the new
file and tell the user its path and the rev it was built from. The
workspace stays, so the session can be continued and built again later.

## Development

- `uv run pytest` runs the tests (they use the example `.gpx` in the repo root).
- Code: `src/gpx_composer/container.py` (BCFZ/BCFS container),
  `song.py` (score model, views, edits, in-memory undo), `workspace.py`
  (sessions: extracted copy, views, git history, build), `music.py`
  (pitches, durations, drums, chord/key guessing), `cli.py`,
  `server.py` + `web/index.html` (viewer/player).
- The GPIF XML is the source of truth; unknown elements round-trip untouched.
