# gpx-composer

Read, analyse, rearrange and write **Guitar Pro 6 `.gpx`** files from the
command line or Python — built to be driven by Claude Code (see
[CLAUDE.md](CLAUDE.md) for the full reference).

Work happens in a **session**: the `.gpx` is extracted once into a workspace
(raw score + readable text views + its own git history), every change is
recorded as a revertable step, and a new `.gpx` is written only at the end.

```bash
uv sync
uv run gpx extract "song.gpx" -o work/song         # start a session
uv run gpx serve work/song --open                  # view + play it in the browser (live-updates)
uv run gpx info work/song                          # overview, tracks, numbered sections
uv run gpx show work/song -t bass -s 3             # a part in compact text notation
uv run gpx harmony work/song -s 3                  # guessed chord progression
uv run gpx edit work/song -m "Short form" -s 1,3,3,21    # one recorded step
uv run gpx edit work/song -m "Down a tone" --transpose -2
uv run python examples/arrange.py work/song        # scripted step: a new lead part
uv run gpx log work/song                           # the steps so far
uv run gpx diff work/song                          # what the last step changed
uv run gpx undo work/song                          # or: gpx revert work/song REV
uv run gpx build work/song -o output/short.gpx     # end: write the new .gpx
uv run pytest
```

What it handles: the BCFZ/BCFS container (read and write), stringed
instruments (tuning, capo, string/fret), keyboards (two staves), drum kit and
other percussion, durations/tuplets/ties, sections, tempo changes, lyrics and
chord diagrams. Anything it doesn't model is kept untouched in the XML, so
files round-trip without losing sound or layout settings.

The viewer uses [alphaTab](https://alphatab.net) (MPL-2.0), loaded from the
jsDelivr CDN, for rendering and playback.

Not supported: Guitar Pro 3–5 (`.gp3/4/5`) and 7/8 (`.gp`) files, writing
bends/slides/harmonics (they are preserved when present), expanding repeats.

## License

MIT — see [LICENSE](LICENSE).
