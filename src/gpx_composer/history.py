"""Version history for .gpx files written by this library.

Every save keeps a numbered copy of the file next to it:

    <dir>/.history/<file name>/v0001.gpx, v0002.gpx, ...
    <dir>/.history/<file name>/log.jsonl    one JSON line per version

If a file already existed before its first tracked save, it is kept as
v0000 so the very first change can be undone too. Reverting never deletes
anything: it records the current file (if it is not yet a version) and then
saves the chosen version as a new version.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

HISTORY_DIR = ".history"


def history_dir(path: str | Path) -> Path:
    path = Path(path).resolve()
    return path.parent / HISTORY_DIR / path.name


def versions(path: str | Path) -> list[dict]:
    """All recorded versions of a file, oldest first."""
    log = history_dir(path) / "log.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


def _version_file(path: str | Path, number: int) -> Path:
    return history_dir(path) / f"v{number:04d}{Path(path).suffix}"


def _latest_bytes(path: str | Path) -> bytes | None:
    entries = versions(path)
    if not entries:
        return None
    f = _version_file(path, entries[-1]["version"])
    return f.read_bytes() if f.exists() else None


def record(path: str | Path, message: str, operations: list[str] | None = None, number: int | None = None) -> dict:
    """Copy the current file into the history as a new version."""
    path = Path(path)
    hdir = history_dir(path)
    hdir.mkdir(parents=True, exist_ok=True)
    entries = versions(path)
    if number is None:
        number = entries[-1]["version"] + 1 if entries else 1
    shutil.copyfile(path, _version_file(path, number))
    entry = {
        "version": number,
        "time": datetime.now().isoformat(timespec="seconds"),
        "message": message,
        "operations": operations or [],
        "bytes": path.stat().st_size,
    }
    with (hdir / "log.jsonl").open("a") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def snapshot_existing(path: str | Path) -> dict | None:
    """Before overwriting `path`, make sure its current content is a version."""
    path = Path(path)
    if not path.exists():
        return None
    data = path.read_bytes()
    if not versions(path):
        return record(path, "original file (before first tracked save)", number=0)
    if _latest_bytes(path) != data:
        return record(path, "changed outside gpx-composer (recorded before overwrite)")
    return None


def revert(path: str | Path, version: int) -> dict:
    """Restore `version` of a file; the restore itself becomes a new version."""
    path = Path(path)
    source = _version_file(path, version)
    if not source.exists():
        known = [e["version"] for e in versions(path)]
        raise FileNotFoundError(f"{path.name} has no version {version}; known versions: {known}")
    snapshot_existing(path)
    shutil.copyfile(source, path)
    return record(path, f"revert to v{version:04d}")
