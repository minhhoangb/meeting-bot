"""OS-independent two-source capture. Callbacks must only enqueue, never run models."""

from __future__ import annotations

import math
import sys
import time
from threading import Event, Lock, RLock, Thread, current_thread
from typing import Callable

from worker.personal.models import AudioFrame


class CaptureError(RuntimeError):
    pass


def _backend():
    if sys.platform == "win32":
        from worker.personal import capture_windows

        return capture_windows
    if sys.platform == "linux":
        from worker.personal import capture_linux

        return capture_linux
    raise CaptureError(f"Unsupported audio capture platform: {sys.platform}")


def list_devices() -> list[dict]:
    """List explicit mic/loopback choices; never select a default device."""
    return _backend().list_devices()


class AudioCapture:
    def __init__(self, loopback_id: str, mic_id: str | None,
                 on_frame: Callable[[AudioFrame], None]):
        self.loopback_id = loopback_id
        self.mic_id = mic_id
        self.on_frame = on_frame
        self._lifecycle = Lock()
        self._gate = RLock()
        self._running = Event()
        self._state = "new"
        self._error: Exception | None = None
        self._streams = []
        self._threads: list[Thread] = []
        self._epoch = 0.0
        self._next_ms = {"mic": 0, "remote": 0}
        self._opened_ms = {}

    @property
    def error(self) -> Exception | None:
        with self._gate:
            return self._error

    def check_error(self) -> None:
        """Poll while recording; stop/pause also raise any asynchronous failure."""
        error = self.error
        if error is not None:
            raise CaptureError(str(error)) from error

    def start(self) -> None:
        with self._lifecycle:
            if self._state != "new":
                raise RuntimeError("Capture can only start once; use resume after pause")
            self._epoch = time.monotonic()
            self._open()

    def _open(self) -> None:
        backend = _backend()
        devices = {d["id"]: d["kind"] for d in backend.list_devices()}
        selected = [(self.loopback_id, "loopback", "remote")]
        if self.mic_id is not None:
            selected.append((self.mic_id, "mic", "mic"))
        for device_id, kind, _ in selected:
            if devices.get(device_id) != kind:
                raise ValueError(f"Selected {kind} device is unavailable or has wrong kind: {device_id}")
        self._streams = []
        self._threads = []
        try:
            for device_id, _, source in selected:
                self._opened_ms[source] = round((time.monotonic() - self._epoch) * 1000)
                self._streams.append((source, backend.open_stream(device_id)))
            self._running.set()
            self._state = "recording"
            for source, stream in self._streams:
                thread = Thread(target=self._pump, args=(source, stream), daemon=True,
                                name=f"capture-{source}")
                self._threads.append(thread)
                thread.start()
        except Exception:
            self._halt()
            self._state = "stopped"
            raise

    def _pump(self, source, stream) -> None:
        try:
            while self._running.is_set():
                pcm = stream.read()
                with self._gate:
                    if not self._running.is_set():
                        break
                    if not pcm:
                        raise CaptureError("Audio stream ended unexpectedly")
                    duration_ms = len(pcm) * 1000 / (2 * stream.channels * stream.sample_rate)
                    start_ms = max(self._opened_ms[source], self._next_ms[source],
                                   round((stream.captured_at - self._epoch) * 1000), 0)
                    frame = AudioFrame(source, start_ms, stream.sample_rate, stream.channels, pcm)
                    self._next_ms[source] = start_ms + math.ceil(duration_ms)
                    self.on_frame(frame)
        except Exception as error:
            with self._gate:
                if not self._running.is_set():
                    return
                self._error = CaptureError(f"{source}: {error}")
                self._running.clear()
            self._close_streams()

    def _close_streams(self) -> None:
        for source, stream in self._streams:
            try:
                stream.close()
            except Exception as error:
                with self._gate:
                    if self._error is None:
                        self._error = CaptureError(f"Closing {source}: {error}")

    def _halt(self) -> None:
        with self._gate:
            self._running.clear()
        self._close_streams()
        for thread in self._threads:
            if thread is not current_thread():
                thread.join(timeout=5)
                if thread.is_alive() and self._error is None:
                    self._error = CaptureError("Capture reader did not stop")

    def pause(self) -> None:
        with self._lifecycle:
            if self._state != "recording":
                raise RuntimeError("Capture is not recording")
            self._halt()
            self._state = "paused"
            self.check_error()

    def resume(self) -> None:
        with self._lifecycle:
            self.check_error()
            if self._state != "paused":
                raise RuntimeError("Capture is not paused")
            self._open()

    def stop(self) -> None:
        with self._lifecycle:
            self._halt()
            self._state = "stopped"
            self.check_error()
