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
- Original files are never modified; always write to a new file
  (put new arrangements in `output/`).
- **Keep history while working** (see "History and reverting" below): save
  through `Song.save` / `gpx` commands so every version is kept, give saves a
  meaningful `message=`, and never delete `.history/` folders.

## Answering questions about a song

Start with `uv run gpx info FILE` (metadata, tempo map, key, tracks with
ranges, numbered sections). Then use the narrowest command that answers:

| Question | Command |
|---|---|
| what's in it / structure | `gpx info FILE`, `gpx sections FILE` |
| what does a part play | `gpx show FILE -t bass -b 17-24` or `-s 3` (section 3) |
| chords / progression | `gpx harmony FILE -s 3 [--per beat\|half\|bar] [-t steel,piano]` |
| range, techniques, drum usage, key guess | `gpx stats FILE [-t drum]` |
| lyrics | `gpx lyrics FILE` |
| anything programmatic | `gpx json FILE -t 2 -b 1-8` or the Python API |

For a deep dive, `gpx extract FILE -o work/<name>` writes `summary.md`,
`tracks/NN-name.txt` (full compact notation per track), `harmony.txt`,
`stats.json`, `lyrics.txt` and `song.json`. Read the per-track text files
with ranges/grep rather than whole; `song.json` is large and meant for
scripts or `jq`.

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

## Making arrangements

Quick ones from the CLI (bars/sections refer to the *original* numbering):

```bash
uv run gpx arrange FILE -o output/short.gpx --tracks steel,bass,drum \
    --sections 1,3,12,3,21 --transpose -2 --tempo 92 --title "Short version"
```

Anything more: write a Python script (see `examples/arrange.py`):

```python
from gpx_composer import Song
song = Song.load("song.gpx")
song.sections()                       # [{'section':1,'start':1,'end':8,'text':'A: Intro',...}]
song.select_tracks(["Steel", "Bass", "Drum"])   # keep + reorder
song.remove_tracks(["Shaker"])
song.rearrange_bars(song.section_bars(1, 2, 3, 3) + [None])  # None = empty bar
song.rearrange_bars("1-8,17-24,17-24")           # or a range string
song.transpose(-2, tracks=None, bars=None)       # drums untouched; returns warnings
lead = song.duplicate_track("Steel", "Lead", empty=True)  # returns its track number
song.set_bar("Lead", 1, "4:G4 8:A4 8:B4~ 2:~B4{vib}")      # voice 1, staff 1
song.set_bar("Piano", 3, "1:C3,G3", staff=2)
song.set_bars("Drum", 5, "8:kick,hh 8:hh 8:snare,hh 8:hh 2:r | 1:crash,kick")
song.copy_bars("17-24", dst_bar=33, track="Bass")         # or src_track=...
song.clear_bars("Distortion", "1-16")
song.set_tempo(100); song.set_tempo(110, bar=33); song.scale_tempo(0.9)
song.rename_track(1, "Acoustic"); song.title = "My version"
song.save("output/my-version.gpx")
print(song.warnings)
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
- After building an arrangement, verify it: reload the saved file and run
  `gpx info` / `gpx show` on it.
- Guitar Pro shares identical bars/beats/notes by id. The library copies on
  write, so editing one bar never changes another — but don't hand-edit the
  XML ids unless you use `gpx unpack`/`gpx pack` and know the format.

## History and reverting

`.gpx` files are git-ignored, so the library keeps their history itself.

- **Every save is a version.** `song.save(path, message="...")` (and
  `gpx arrange`, `gpx pack`) copies the result to
  `.history/<file name>/vNNNN.gpx` next to the file and appends to
  `log.jsonl` there: time, message and the edits made since the last save
  (e.g. `transpose(-2)`, `set_bar('Lead', 3, ...)`). If the file already
  existed, its previous content is kept as `v0000` first.
- `uv run gpx history FILE` lists versions with their edits;
  `uv run gpx revert FILE 3` restores v0003. Reverting never deletes
  anything: the restore is recorded as a new version, so it can be undone.
- **Within a script**, every edit is logged in `song.log` and can be undone
  with `song.undo(steps=1)` (last 50 edits). An edit that raises leaves the
  song unchanged.
- When working iteratively on an arrangement, save after each meaningful
  step with a message describing it, so the user can go back to any step.
  When you change something, tell the user which version it is.
- `keep_history=False` is only for throwaway files (tests, scratch output).

## Development

- `uv run pytest` runs the tests (they use the example `.gpx` in the repo root).
- Code: `src/gpx_composer/container.py` (BCFZ/BCFS container), `history.py` (file versions),
  `song.py` (score model, views, edits), `music.py` (pitches, durations,
  drums, chord/key guessing), `cli.py`.
- The GPIF XML is the source of truth; unknown elements round-trip untouched.
