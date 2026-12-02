# gpx-composer

Read, analyse, rearrange and write **Guitar Pro 6 `.gpx`** files from the
command line or Python — built to be driven by Claude Code (see
[CLAUDE.md](CLAUDE.md) for the full reference).

```bash
uv sync
uv run gpx info  "song.gpx"                  # overview, tracks, numbered sections
uv run gpx show  "song.gpx" -t bass -s 3     # a part in compact text notation
uv run gpx harmony "song.gpx" -s 3           # guessed chord progression
uv run gpx extract "song.gpx" -o work/song   # text/JSON files for analysis
uv run gpx arrange "song.gpx" -o output/short.gpx --tracks steel,bass,drum \
    --sections 1,3,3,21 --transpose -2
uv run python examples/arrange.py "song.gpx" # scripted arrangement with a new part
uv run gpx history output/short.gpx           # saved versions + edits; `gpx revert FILE N`
uv run pytest
```

What it handles: the BCFZ/BCFS container (read and write), stringed
instruments (tuning, capo, string/fret), keyboards (two staves), drum kit and
other percussion, durations/tuplets/ties, sections, tempo changes, lyrics and
chord diagrams. Anything it doesn't model is kept untouched in the XML, so
files round-trip without losing sound or layout settings.

Not supported: Guitar Pro 3–5 (`.gp3/4/5`) and 7/8 (`.gp`) files, writing
bends/slides/harmonics (they are preserved when present), expanding repeats.

## License

MIT — see [LICENSE](LICENSE).
