"""Read, analyse, rearrange and write Guitar Pro 6 (.gpx) scores."""

from .container import GpxFormatError, read_gpx, write_gpx
from .song import Song, Track, parse_ranges
from .workspace import Workspace, WorkspaceError

__all__ = ["Song", "Track", "Workspace", "WorkspaceError", "GpxFormatError", "parse_ranges", "read_gpx", "write_gpx"]
