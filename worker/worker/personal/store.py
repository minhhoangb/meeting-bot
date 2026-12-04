"""A single writer per session; the journal is the recovery source of truth."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from worker.personal.models import TranscriptEvent


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _stage(destination: Path, content: bytes) -> Path:
    """Flush a complete replacement on the same filesystem before publishing it."""
    fd, name = tempfile.mkstemp(prefix=f".{destination.name}-", suffix=".tmp", dir=destination.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


class LocalStore:
    """Create with a chosen root, or open an existing session without recording.

    Keep one instance per session. Calls on that instance are thread safe.
    A newline commits each journal event; a torn final line is ignored on recovery.
    """

    def __init__(self, session_dir: Path):
        self.session_dir = Path(session_dir).expanduser().resolve()
        self._lock = Lock()
        self._session = json.loads((self.session_dir / "session.json").read_text(encoding="utf-8"))
        self._latest, self._seq, self._valid_bytes = self._read_journal()

    @classmethod
    def create(cls, root: Path, session_id: str, metadata: dict) -> LocalStore:
        # Restrict IDs to portable single directory names on both Windows and Linux.
        if (not isinstance(session_id, str) or not re.fullmatch(r"[\w-]+", session_id)
                or len(session_id) > 120
                or session_id.upper() in {"CON", "PRN", "AUX", "NUL"}
                or re.fullmatch(r"(?:COM|LPT)[0-9¹²³]", session_id, re.IGNORECASE)):
            raise ValueError("session_id must be a portable directory name")
        # Metadata has an explicit allowlist so credentials never enter session.json.
        if not isinstance(metadata, dict) or metadata.keys() - {"title", "started_at", "sources", "status"}:
            raise ValueError("unsupported session metadata; credentials must not be saved")
        if any(not isinstance(value, str) for key, value in metadata.items() if key != "sources"):
            raise ValueError("session metadata values must be strings")
        if "sources" in metadata and (
            not isinstance(metadata["sources"], list)
            or any(source not in ("mic", "remote") for source in metadata["sources"])
        ):
            raise ValueError("sources must contain mic or remote")
        session = {
            "session_id": session_id,
            "metadata": {"started_at": datetime.now(timezone.utc).isoformat(), "status": "created", **metadata},
            "applied_seq": 0,
            "note_state": {"topics": [], "applied_seq": 0, "final": False},
        }
        session_bytes = _json(session)
        root = Path(root).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        session_dir = root / session_id
        session_dir.mkdir()  # Exclusive: never reuse or overwrite a previous meeting.
        for name, content in (
            ("transcript.jsonl", b""),
            ("notes.md", "# Ghi chú cuộc họp\n\nChưa có ghi chú tổng hợp.\n".encode("utf-8")),
            ("session.json", session_bytes),
        ):
            destination = session_dir / name
            temporary = _stage(destination, content)
            try:
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        return cls(session_dir)

    def _read_journal(self) -> tuple[dict[str, TranscriptEvent], int, int]:
        latest: dict[str, TranscriptEvent] = {}
        seq = valid_bytes = 0
        with (self.session_dir / "transcript.jsonl").open("rb") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.endswith(b"\n"):
                    break
                try:
                    event = TranscriptEvent(**json.loads(line))
                    previous = latest.get(event.utterance_id)
                    if event.seq != seq + 1 or (previous and event.revision <= previous.revision):
                        raise ValueError("sequence or revision does not increase")
                except (ValueError, TypeError) as error:
                    raise ValueError(f"invalid transcript journal at line {line_number}") from error
                latest[event.utterance_id] = event
                seq = event.seq
                valid_bytes += len(line)
        return latest, seq, valid_bytes

    def append(self, event: TranscriptEvent) -> TranscriptEvent:
        with self._lock:
            if event.seq is not None:
                raise ValueError("only the store may assign seq")
            previous = self._latest.get(event.utterance_id)
            if previous and event.revision <= previous.revision:
                raise ValueError("revision must increase for each utterance")
            saved = replace(event, seq=self._seq + 1)
            record = _json(asdict(saved)) + b"\n"
            content = memoryview(record)
            with (self.session_dir / "transcript.jsonl").open("r+b", buffering=0) as stream:
                stream.seek(self._valid_bytes)
                stream.truncate()  # Remove only a torn, uncommitted tail from a previous run.
                try:
                    while content:
                        written = stream.write(content)
                        if not written:
                            raise OSError("could not write transcript")
                        content = content[written:]
                    os.fsync(stream.fileno())
                except BaseException:
                    stream.truncate(self._valid_bytes)
                    raise
            self._latest[saved.utterance_id] = saved
            self._seq = saved.seq
            self._valid_bytes += len(record)
            return saved

    def replay(self) -> list[TranscriptEvent]:
        with self._lock:
            latest, _, _ = self._read_journal()
            return sorted(latest.values(), key=lambda event: (event.start_ms, event.source, event.utterance_id))

    def notes_snapshot(self) -> tuple[str, dict]:
        with self._lock:
            return ((self.session_dir / "notes.md").read_text(encoding="utf-8"),
                    json.loads(_json(self._session["note_state"])))

    def update_recording(self, state: dict) -> None:
        """Publish capture status without replacing the notes/checkpoint schema."""
        allowed = {"status", "duration_seconds", "sources", "audio_retained", "missing_signal", "error"}
        if state.keys() - allowed or state.get("status") not in {
            "starting", "recording", "paused", "completed", "failed"
        }:
            raise ValueError("invalid recording state")
        with self._lock:
            session = {**self._session, "recording": state,
                       "metadata": {**self._session["metadata"], "status": state["status"]}}
            destination = self.session_dir / "session.json"
            temporary = _stage(destination, _json(session))
            try:
                os.replace(temporary, destination)
                self._session = session
            finally:
                temporary.unlink(missing_ok=True)

    def save_notes(self, markdown: str, state: dict) -> None:
        """Save a revision; failures propagate so callers cannot report a false save.

        Two files cannot be replaced atomically together. On a process crash between
        replacements, replay the journal and regenerate notes rather than trusting
        the checkpoint alone.
        """
        with self._lock:
            applied_seq = state.get("applied_seq")
            if (type(applied_seq) is not int
                    or not self._session["applied_seq"] <= applied_seq <= self._seq):
                raise ValueError("notes checkpoint must not go backwards or beyond the transcript")
            if not isinstance(state.get("topics"), list) or type(state.get("final")) is not bool:
                raise ValueError("notes state requires topics and final")
            session = {**self._session, "applied_seq": applied_seq, "note_state": state}
            session_content = _json(session)
            notes_path = self.session_dir / "notes.md"
            session_path = self.session_dir / "session.json"
            staged: list[Path] = []
            try:
                new_notes = _stage(notes_path, markdown.encode("utf-8"))
                staged.append(new_notes)
                new_session = _stage(session_path, session_content)
                staged.append(new_session)
                previous_notes = _stage(notes_path, notes_path.read_bytes())
                staged.append(previous_notes)
                os.replace(new_notes, notes_path)
                try:
                    os.replace(new_session, session_path)
                except BaseException:
                    try:
                        os.replace(previous_notes, notes_path)
                    except OSError as recovery_error:
                        # Keep the last good document even if a new lock blocks rollback.
                        staged.remove(previous_notes)
                        raise OSError(f"notes rollback failed; recovery copy: {previous_notes}") from recovery_error
                    raise
                self._session = json.loads(session_content)
            finally:
                for temporary in staged:
                    temporary.unlink(missing_ok=True)
