"""A local, explicitly started recording; audio callbacks never touch the disk."""

from __future__ import annotations

import queue
import struct
import time
import wave
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from threading import Event, Lock, Thread

from worker.personal.capture import AudioCapture, CaptureError
from worker.personal.store import LocalStore
from worker.personal.transcription import LiveTranscription
from worker.transcribe import WhisperTranscriber
from worker.config import Settings
from worker.personal.notes import NoteUpdater, configured_note_model


_CONFIGURED = object()


class RecordingSession:
    def __init__(self, directory: Path, title: str, loopback_id: str, mic_id: str | None,
                 *, transcriber=None, note_model=_CONFIGURED):
        self.directory = Path(directory)
        self.title = title
        self.loopback_id = loopback_id
        self.mic_id = mic_id
        self._sources = ["remote"] + (["mic"] if mic_id is not None else [])
        self._pending = queue.Queue(maxsize=200)
        self._done = Event()
        self._lock = Lock()
        self._peaks = {source: 0 for source in self._sources}
        self._levels = {source: (0, 0.0) for source in self._sources}
        self._writer_error = None
        self._failure = None
        self._created = False
        self._closed = False
        self._active_since = None
        self._elapsed = 0.0
        self._started_at = None
        self._store = None
        self._live = None
        self._notes = None
        self._note_model = note_model
        self._transcriber = transcriber
        self._writer = Thread(target=self._write, name="recording-writer", daemon=True)
        self._capture = AudioCapture(loopback_id, mic_id, self._enqueue)

    @property
    def backlog_seconds(self):
        return self._live.backlog_seconds if self._live else 0

    def transcript_snapshot(self):
        return self._live.snapshot() if self._live else (0, [])

    def notes_snapshot(self):
        return self._notes.snapshot() if self._notes else {
            "markdown": "No compiled notes yet.", "status": "waiting",
            "message": "Note generation has not started.", "applied_seq": 0, "final": False}

    @property
    def elapsed(self) -> float:
        return self._elapsed + (time.monotonic() - self._active_since
                                if self._active_since is not None else 0)

    @property
    def levels(self) -> dict[str, float]:
        with self._lock:
            return {source: peak / 32768 if self._active_since is not None
                    and time.monotonic() - timestamp < 0.5 else 0
                    for source, (peak, timestamp) in self._levels.items()}

    @property
    def missing_sources(self) -> list[str]:
        with self._lock:
            return [source for source in self._sources if self._peaks[source] == 0]

    def _enqueue(self, frame) -> None:
        try:
            self._pending.put_nowait(frame)
        except queue.Full as error:
            raise CaptureError("Audio backlog: disk writer cannot keep up") from error

    def _write(self) -> None:
        recordings = {}
        formats = {}
        try:
            with ExitStack() as files:
                while not self._done.is_set() or not self._pending.empty():
                    try:
                        frame = self._pending.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    if frame is None:
                        self._live.boundary()
                        continue
                    audio_format = (frame.channels, frame.sample_rate)
                    if frame.source not in recordings:
                        recording = files.enter_context(wave.open(
                            str(self.directory / f"{frame.source}.wav"), "wb"))
                        recording.setnchannels(frame.channels)
                        recording.setsampwidth(2)
                        recording.setframerate(frame.sample_rate)
                        recordings[frame.source] = recording
                        formats[frame.source] = audio_format
                    if formats[frame.source] != audio_format:
                        raise CaptureError("Audio format changed; start a new recording")
                    recordings[frame.source].writeframes(frame.pcm)
                    peak = max(abs(sample[0]) for sample in struct.iter_unpack("<h", frame.pcm))
                    with self._lock:
                        self._peaks[frame.source] = max(self._peaks[frame.source], peak)
                        self._levels[frame.source] = (peak, time.monotonic())
                    # Keep draining WAV even if ASR failed; the UI will stop capture.
                    if self._live.error is None:
                        try:
                            self._live.submit(frame)
                        except RuntimeError:
                            if self._live.error is None:
                                raise
        except Exception as error:
            self._writer_error = error

    def _save_metadata(self, status: str) -> None:
        metadata = {
            "status": status,
            "duration_seconds": round(self.elapsed, 3),
            "sources": {"remote": self.loopback_id, "mic": self.mic_id},
            "audio_retained": True,
            "missing_signal": self.missing_sources,
            "error": self._failure,
        }
        self._store.update_recording(metadata)

    def start(self) -> None:
        if self._created or self._closed:
            raise RuntimeError("Create a new session to start another recording")
        self._started_at = datetime.now().astimezone().isoformat()
        self._store = LocalStore.create(self.directory.parent, self.directory.name, {
            "title": self.title, "started_at": self._started_at,
            "sources": self._sources, "status": "starting"})
        self._created = True
        try:
            settings = Settings.from_env()
            model = self._transcriber if self._transcriber is not None else WhisperTranscriber(
                settings.whisper_model)
            note_model = (configured_note_model(settings) if self._note_model is _CONFIGURED
                          else self._note_model)
            self._notes = NoteUpdater(self._store, note_model)
            self._notes.start()
            self._live = LiveTranscription(self._store, model, notes=self._notes)
            self._save_metadata("starting")
            self._live.start()
            self._writer.start()
            self._capture.start()
            self._active_since = time.monotonic()
            self._save_metadata("recording")
        except Exception as error:
            self._failure = str(error)
            try:
                self.stop()
            except Exception as cleanup_error:
                error.add_note(f"Cleanup: {cleanup_error}; data: {self.directory}")
            raise

    def check_error(self) -> None:
        if self._writer_error is not None:
            raise CaptureError(f"Cannot save audio: {self._writer_error}") from self._writer_error
        if self._live is not None and self._live.error is not None:
            raise self._live.error
        self._capture.check_error()

    def _freeze_clock(self) -> None:
        if self._active_since is not None:
            self._elapsed += time.monotonic() - self._active_since
            self._active_since = None

    def pause(self) -> None:
        try:
            self._capture.pause()
        finally:
            self._freeze_clock()
        self.check_error()
        # This marker follows all accepted frames without waiting on a failed writer.
        try:
            self._pending.put_nowait(None)
        except queue.Full as error:
            raise CaptureError("The audio storage queue overflowed while pausing") from error
        self._save_metadata("paused")

    def resume(self) -> None:
        self.check_error()
        try:
            self._capture.resume()
            self._active_since = time.monotonic()
            self._save_metadata("recording")
        except Exception as error:
            self._failure = str(error)
            raise

    def stop(self) -> None:
        if not self._created or self._closed:
            return
        error = None
        try:
            self._capture.stop()
        except Exception as caught:
            error = caught
        finally:
            self._freeze_clock()
            self._done.set()
            if self._writer.ident is not None:
                self._writer.join()
            if self._live is not None:
                self._live.stop()
            if self._notes is not None:
                self._notes.stop()
            self._closed = True
        if self._writer_error is not None:
            error = CaptureError(f"Cannot save audio: {self._writer_error}")
        if self._live is not None and self._live.error is not None:
            error = self._live.error
        if error is not None:
            self._failure = str(error)
        try:
            self._save_metadata("failed" if self._failure else "completed")
        except Exception as metadata_error:
            if error is None:
                raise
            error.add_note(f"Cannot update session.json: {metadata_error}")
        if error is not None:
            raise error
