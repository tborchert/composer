"""Example arrangement: a short version with a new lead line.

uv run python examples/arrange.py "The Rolling Stones - You Cant Always Get What You Want.gpx"
"""

import sys
from pathlib import Path

from gpx_composer import Song

src = Path(sys.argv[1])
song = Song.load(src)

for s in song.sections():
    print(f"S{s['section']}: bars {s['start']}-{s['end']} {s['text']}")

# Keep three instruments, in this order.
song.select_tracks(["Steel", "Bass", "Drum"])

# Intro, verse, chorus, chorus again, then the outro; one empty bar at the end.
song.rearrange_bars(song.section_bars(1, 2, 3, 3, 21) + [None])

# Down a whole step (drums are left alone).
for warning in song.transpose(-2):
    print("warning:", warning)

# A new lead part using the steel guitar's sound, written in compact notation.
lead = song.duplicate_track("Steel", "Lead", empty=True)
song.set_bars(
    lead,
    1,
    "4:D5 8:C5 8:A#4~ 2:~A#4 | 4:F5 4:D5 2:C5{vib} | 4.:A#4 8:A4 4:G4 4:F4 | 1:G4{lr}",
)

song.title = f"{song.title} (short version)"
out = song.save(Path("output") / f"{src.stem} - short.gpx")
print(f"wrote {out}")
print(Song.load(out).summary())
