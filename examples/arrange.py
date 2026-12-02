"""Example scripted step in a session: add a lead part.

    uv run gpx extract "song.gpx" -o work/song
    uv run python examples/arrange.py work/song
    uv run gpx diff work/song

Everything inside one `ws.edit(...)` block is recorded as one step in the
workspace history; if the block raises, nothing is recorded.
"""

import sys

from gpx_composer import Workspace

ws = Workspace(sys.argv[1])

with ws.edit("Add a Lead track with an intro melody") as song:
    lead = song.duplicate_track(1, "Lead", empty=True)  # same sound as track 1
    song.set_bars(lead, 1, "4:G4 8:F4 8:E4~ 2:~E4 | 4:A4 4:G4 2:F4{vib} | 4.:E4 8:D4 4:C4 4:D4 | 1:C4{lr}")

print(f"recorded {ws.last_rev}: {ws.log()[0]['message']}")
for warning in song.warnings:
    print("warning:", warning)
print(song.format_track(lead, range(1, 5)))
