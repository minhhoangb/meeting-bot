"""WASAPI mic and loopback inputs, imported only when Windows capture is used."""

from __future__ import annotations

import queue
import re
import time
from threading import Event, Lock

from worker.personal.capture import CaptureError


def _audio():
    try:
        import pyaudiowpatch

        return pyaudiowpatch
    except ImportError as error:
        raise CaptureError("Windows capture requires PyAudioWPatch; install requirements-personal.txt "
                           "using a Python version supported by its Windows wheels") from error


def list_devices() -> list[dict]:
    pa = _audio().PyAudio()
    try:
        host = pa.get_host_api_info_by_type(_audio().paWASAPI)["index"]
        devices = []
        for index in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(index)
            if info["hostApi"] == host and info["maxInputChannels"] > 0:
                devices.append({"id": f"wasapi:{index}", "label": info["name"],
                                "kind": "loopback" if info.get("isLoopbackDevice") else "mic"})
        return devices
    except OSError as error:
        raise CaptureError(f"Cannot list WASAPI audio devices: {error}") from error
    finally:
        pa.terminate()


def open_stream(device_id: str):
    if not re.fullmatch(r"wasapi:\d+", device_id):
        raise ValueError("Expected wasapi:<device-index>")
    return _WasapiStream(int(device_id[7:]))


class _WasapiStream:
    def __init__(self, index: int):
        self._module = _audio()
        self._pa = self._module.PyAudio()
        self._pending = queue.Queue(maxsize=100)
        self._closed = Event()
        self._close_lock = Lock()
        self._error: CaptureError | None = None
        self._stream = None
        try:
            info = self._pa.get_device_info_by_index(index)
            host = self._pa.get_host_api_info_by_type(self._module.paWASAPI)["index"]
            if info["hostApi"] != host or info["maxInputChannels"] < 1:
                raise ValueError("Selected device is not a WASAPI recording input")
            self.sample_rate = int(info["defaultSampleRate"])
            self.channels = int(info["maxInputChannels"])
            self._stream = self._pa.open(
                format=self._module.paInt16, channels=self.channels, rate=self.sample_rate,
                input=True, input_device_index=index, frames_per_buffer=self.sample_rate // 50,
                stream_callback=self._callback, start=False,
            )
            self._stream.start_stream()
        except Exception as error:
            self.close()
            raise CaptureError(f"Cannot open WASAPI device {index}: {error}") from error

    def _callback(self, pcm, frame_count, time_info, status):
        if self._closed.is_set():
            return None, self._module.paAbort
        if status:
            self._error = CaptureError(f"WASAPI input status {status} (overflow or audio discontinuity)")
            return None, self._module.paAbort
        now = time.monotonic()
        adc = time_info.get("input_buffer_adc_time", 0)
        current = time_info.get("current_time", 0)
        captured_at = now - (current - adc if current >= adc > 0 else frame_count / self.sample_rate)
        try:
            self._pending.put_nowait((pcm, captured_at))
        except queue.Full:
            self._error = CaptureError("WASAPI audio backlog: consumer cannot keep up")
            return None, self._module.paAbort
        return None, self._module.paContinue

    def read(self) -> bytes:
        while not self._closed.is_set():
            if self._error is not None:
                raise self._error
            try:
                pcm, self.captured_at = self._pending.get(timeout=0.1)
                return pcm
            except queue.Empty:
                if not self._closed.is_set() and not self._stream.is_active():
                    raise CaptureError("WASAPI input stopped or device disconnected")
        return b""

    def close(self) -> None:
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
            try:
                if self._stream is not None:
                    try:
                        if self._stream.is_active():
                            self._stream.stop_stream()
                    finally:
                        self._stream.close()
            finally:
                self._pa.terminate()
