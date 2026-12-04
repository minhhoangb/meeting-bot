"""Single ASR/journal worker, with bounded audio backlog and display snapshots."""

from __future__ import annotations

import queue
from collections import OrderedDict
from threading import Event, Lock, Thread

from worker.personal.asr import RollingTranscriber


class LiveTranscription:
    def __init__(self, store, transcriber, *, max_backlog_seconds=120, notes=None):
        self.store = store
        self.notes = notes
        self._rolling = RollingTranscriber(transcriber, self._publish)
        self._pending = queue.Queue()
        self._done = Event()
        self._lock = Lock()
        self._backlog = 0.0
        self._limit = max_backlog_seconds
        self._error = None
        self._input_error = None
        self._visible = OrderedDict()
        self._version = 0
        self._thread = Thread(target=self._work, name="personal-asr", daemon=True)

    @property
    def error(self):
        with self._lock:
            return self._error or self._input_error

    @property
    def backlog_seconds(self):
        with self._lock:
            return self._backlog

    def snapshot(self):
        with self._lock:
            return self._version, sorted(self._visible.values(), key=lambda e: (e.start_ms, e.source))

    def start(self):
        self._thread.start()

    def submit(self, frame):
        duration = len(frame.pcm) / (2 * frame.channels * frame.sample_rate)
        with self._lock:
            if self._error or self._input_error or self._done.is_set():
                raise RuntimeError(f"Transcription stopped: {self._error or self._input_error or 'session closed'}")
            if self._backlog + duration > self._limit:
                self._input_error = RuntimeError(
                    f"Transcription queue overflow ({self._limit:g} seconds). WAV files have been kept; the transcript is incomplete.")
                raise self._input_error
            self._backlog += duration
            self._pending.put_nowait((frame, duration))

    def boundary(self):
        self._pending.put_nowait((None, 0))

    def stop(self):
        self._done.set()
        if self._thread.ident is not None:
            self._thread.join()

    def _publish(self, event):
        try:
            saved = self.notes.accept(event) if self.notes else self.store.append(event)
        except Exception as error:
            raise RuntimeError(f"Could not save the transcript: {error}") from error
        with self._lock:
            self._visible[saved.utterance_id] = saved
            while len(self._visible) > 200:
                self._visible.popitem(last=False)
            self._version += 1

    def _work(self):
        try:
            while not self._done.is_set() or not self._pending.empty():
                try:
                    frame, duration = self._pending.get(timeout=.05)
                except queue.Empty:
                    continue
                try:
                    if frame is None:
                        self._rolling.flush()
                    else:
                        self._rolling.push(frame)
                finally:
                    with self._lock:
                        self._backlog = max(0, self._backlog - duration)
            self._rolling.flush()
        except Exception as error:
            with self._lock:
                self._error = RuntimeError(f"Transcription or transcript saving failed: {error}")
        finally:
            # Release queued PCM even after a model/storage failure.
            while not self._pending.empty():
                self._pending.get_nowait()
            self._rolling = None
