"""Workspaces: the extracted, version-controlled copy a session works on.

    gpx extract song.gpx -o work/song      # once, at the start
    ... edits (each one is a commit) ...
    gpx build work/song -o output/x.gpx    # once, at the end

Layout of a workspace directory:

    workspace.json        source file, creation time, container file order
    container/            the score's raw files (score.gpif XML, ...): the
                          source of truth that edits change and build packs
    summary.md            generated views, rewritten after every edit so a
    harmony.txt           commit's diff shows the musical change; never
    stats.json            edit them by hand
    lyrics.txt
    tracks/NN-name.txt
    .git/                 local history: one commit per edit

History is never rewritten: undo and revert restore an earlier state and
record that as a new commit, so every state of the session stays reachable.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from .container import read_gpx, write_gpx
from .song import Song

CONTAINER = "container"
MANIFEST = "workspace.json"
_VIEWS = ("summary.md", "harmony.txt", "stats.json", "lyrics.txt", "tracks")


class WorkspaceError(RuntimeError):
    pass


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "track"


def is_workspace(path: str | Path) -> bool:
    path = Path(path)
    return path.is_dir() and (path / MANIFEST).exists() and (path / CONTAINER / "score.gpif").exists()


def render_views(song: Song, out: Path) -> list[str]:
    """Write the human/Claude-readable views of a song into `out`."""
    for name in _VIEWS:
        target = out / name
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    (out / "tracks").mkdir(parents=True, exist_ok=True)
    written = ["summary.md"]
    (out / "summary.md").write_text(song.summary() + "\n")
    for tr in song.tracks:
        name = f"tracks/{tr.index:02d}-{_slug(tr.name)}.txt"
        (out / name).write_text(song.format_track(tr) + "\n")
        written.append(name)
    lines = ["# Guessed chords per half bar (all pitched tracks, sounding pitch)"]
    sec_starts = {s["start"]: s for s in song.sections()}
    for row in song.harmony(per="half"):
        if row["bar"] in sec_starts:
            s = sec_starts[row["bar"]]
            lines.append(f"-- S{s['section']} {s['text'] or s['letter']}")
        lines.append(f"bar {row['bar']:>3}: " + " | ".join(row["chords"]))
    (out / "harmony.txt").write_text("\n".join(lines) + "\n")
    written.append("harmony.txt")
    stats = [song.track_stats(t) for t in song.tracks]
    (out / "stats.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False) + "\n")
    written.append("stats.json")
    lyrics = "\n\n".join(f"# {t.name}\n{song.lyrics(t.index)}" for t in song.tracks if song.lyrics(t.index))
    if lyrics:
        (out / "lyrics.txt").write_text(lyrics + "\n")
        written.append("lyrics.txt")
    return written


class Workspace:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not is_workspace(self.path):
            raise WorkspaceError(f"{self.path} is not a workspace (create one with `gpx extract FILE -o {self.path}`)")
        self.manifest = json.loads((self.path / MANIFEST).read_text())
        self.last_rev: str | None = None  # rev recorded by the last edit() block

    # ------------------------------------------------------------ git

    def _git(self, *args: str, check: bool = True) -> str:
        proc = subprocess.run(["git", "-C", str(self.path), *args], capture_output=True, text=True)
        if check and proc.returncode:
            raise WorkspaceError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return proc.stdout

    def _git_bytes(self, *args: str) -> bytes:
        proc = subprocess.run(["git", "-C", str(self.path), *args], capture_output=True)
        if proc.returncode:
            raise WorkspaceError(f"git {' '.join(args)} failed: {proc.stderr.decode(errors='replace').strip()}")
        return proc.stdout

    def resolve(self, rev: str = "HEAD") -> str:
        """Short commit id for a rev (raises WorkspaceError if unknown)."""
        out = self._git("rev-parse", "--short", "--verify", "--quiet", f"{rev}^{{commit}}", check=False).strip()
        if not out:
            raise WorkspaceError(f"unknown step {rev!r}; see `gpx log {self.path}`")
        return out

    def container_files(self, rev: str | None = None) -> dict[str, bytes]:
        """The score's raw files: current working state, or as of `rev`."""
        if rev is None:
            names = self.manifest.get("files") or [p.name for p in (self.path / CONTAINER).iterdir()]
            return {n: (self.path / CONTAINER / n).read_bytes() for n in names if (self.path / CONTAINER / n).exists()}
        rev = self.resolve(rev)
        manifest = json.loads(self._git_bytes("show", f"{rev}:{MANIFEST}"))
        return {n: self._git_bytes("show", f"{rev}:{CONTAINER}/{n}") for n in manifest["files"]}

    # ------------------------------------------------------------ create

    @classmethod
    def create(cls, gpx_file: str | Path, path: str | Path | None = None) -> "Workspace":
        gpx_file = Path(gpx_file)
        path = Path(path) if path else Path("work") / _slug(gpx_file.stem)
        if path.exists() and any(path.iterdir()):
            hint = " (it is already a workspace: keep working in it, or choose another -o)" if is_workspace(path) else ""
            raise WorkspaceError(f"{path} already exists and is not empty{hint}")
        if shutil.which("git") is None:
            raise WorkspaceError("git is required for workspace history")
        files = read_gpx(gpx_file.read_bytes())
        (path / CONTAINER).mkdir(parents=True)
        for name, data in files.items():
            (path / CONTAINER / name).write_bytes(data)
        manifest = {
            "source": str(gpx_file.resolve()),
            "created": datetime.now().isoformat(timespec="seconds"),
            "files": list(files),
        }
        (path / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
        ws = cls(path)
        ws._git("init", "-q")
        if not ws._git("config", "user.email", check=False).strip():
            ws._git("config", "user.email", "gpx-composer@localhost")
            ws._git("config", "user.name", "gpx-composer")
        song = ws.song()
        render_views(song, path)
        ws._git("add", "-A")
        ws._git("commit", "-q", "-m", f"Extract {gpx_file.name}", "-m", f"{song.bar_count} bars; tracks: {', '.join(t.name for t in song.tracks)}")
        return ws

    # ------------------------------------------------------------ reading

    def song(self) -> Song:
        """Load the current state as a Song (changes are not saved until commit)."""
        return Song(self.container_files(), source=str(self.path))

    def log(self) -> list[dict]:
        """Commits, newest first: rev, date, message, details."""
        out = self._git("log", "--format=%h%x1f%ad%x1f%s%x1f%b%x1e", "--date=format:%Y-%m-%d %H:%M:%S")
        entries = []
        for rec in out.split("\x1e"):
            rec = rec.strip("\n")
            if not rec:
                continue
            rev, date, subject, body = (rec.split("\x1f") + ["", "", "", ""])[:4]
            entries.append({"rev": rev, "date": date, "message": subject, "details": body.strip()})
        return entries

    def diff(self, rev: str = "HEAD~1", to: str = "HEAD", raw: bool = False) -> str:
        """Diff between two states; by default only the readable views."""
        paths = [] if raw else ["--", *[v for v in _VIEWS]]
        return self._git("diff", "--stat", rev, to, *paths) + "\n" + self._git("diff", rev, to, *paths)

    def is_clean(self) -> bool:
        return not self._git("status", "--porcelain").strip()

    # ------------------------------------------------------------ writing

    def commit(self, song: Song, message: str) -> str | None:
        """Store `song` as the new state with `message`; returns the new rev
        (None if nothing changed)."""
        song._compact()
        files = dict(song.files)
        files["score.gpif"] = song._xml_bytes()
        container = self.path / CONTAINER
        for p in container.iterdir():
            if p.name not in files:
                p.unlink()
        for name, data in files.items():
            (container / name).write_bytes(data)
        self.manifest["files"] = list(files)
        (self.path / MANIFEST).write_text(json.dumps(self.manifest, indent=2) + "\n")
        render_views(song, self.path)
        self._git("add", "-A")
        if not self._git("status", "--porcelain").strip():
            return None
        details = "\n".join(song.log[song._saved_upto :])
        if song.warnings:
            details += "\n\nWarnings:\n" + "\n".join(f"- {w}" for w in song.warnings)
        args = ["commit", "-q", "-m", message]
        if details.strip():
            args += ["-m", details.strip()]
        self._git(*args)
        song._saved_upto = len(song.log)
        return self._git("rev-parse", "--short", "HEAD").strip()

    @contextmanager
    def edit(self, message: str) -> Iterator[Song]:
        """Make one recorded change:

            with ws.edit("Transpose down a tone") as song:
                song.transpose(-2)

        If the block raises, nothing is written.
        """
        if not self.is_clean():
            raise WorkspaceError(
                f"{self.path} has uncommitted changes; record them with `gpx commit {self.path} -m MESSAGE` "
                f"or discard them with `gpx revert {self.path} HEAD`"
            )
        song = self.song()
        yield song
        self.last_rev = self.commit(song, message)

    def revert(self, rev: str, message: str | None = None) -> str | None:
        """Restore the state at `rev` and record it as a new commit."""
        target = self._git("rev-parse", "--short", rev).strip()
        subject = self._git("log", "-1", "--format=%s", target).strip()
        self._git("restore", f"--source={target}", "--staged", "--worktree", "--", ".")
        self.manifest = json.loads((self.path / MANIFEST).read_text())
        self._git("add", "-A")
        if not self._git("status", "--porcelain").strip():
            return None
        self._git("commit", "-q", "-m", message or f"Revert to {target} ({subject})")
        return self._git("rev-parse", "--short", "HEAD").strip()

    def undo(self, steps: int = 1) -> str | None:
        """Go back `steps` changes (recorded as a new commit, so it can be undone too)."""
        count = int(self._git("rev-list", "--count", "HEAD").strip())
        if steps >= count:
            raise WorkspaceError(f"only {count - 1} change(s) to undo")
        return self.revert(f"HEAD~{steps}", f"Undo {steps} change(s)")

    def commit_manual(self, message: str) -> str | None:
        """Record hand edits to container/ files (views are regenerated)."""
        song = self.song()  # validates that the files still parse
        return self.commit(song, message)

    def build(self, out: str | Path, force: bool = False) -> Path:
        """Write the current state as a .gpx (the end of a session)."""
        out = Path(out)
        if out.exists() and not force:
            raise WorkspaceError(f"{out} exists; choose another name or pass force=True / --force")
        if not self.is_clean():
            raise WorkspaceError(f"{self.path} has uncommitted changes; commit or revert them first")
        song = self.song()
        out.parent.mkdir(parents=True, exist_ok=True)
        files = dict(song.files)
        out.write_bytes(write_gpx(files))
        return out
