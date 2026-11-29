"""PulseAudio / PipeWire with pipewire-pulse. No changes to audio routing."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import time
from threading import Event, Lock, Thread

from worker.personal.capture import CaptureError


def _check_tools() -> None:
    for command in ("pactl", "parec"):
        if shutil.which(command) is None:
            raise CaptureError(f"Missing {command}; install PulseAudio client tools and use "
                               "a PulseAudio session or PipeWire with pipewire-pulse")


def list_devices() -> list[dict]:
    _check_tools()
    try:
        result = subprocess.run(["pactl", "--format=json", "list", "sources"],
                                capture_output=True, text=True, encoding="utf-8",
                                check=True, timeout=10, shell=False)
    except (OSError, subprocess.SubprocessError) as error:
        detail = getattr(error, "stderr", None) or str(error)
        raise CaptureError(f"pactl cannot access the desktop audio session: {detail}") from error
    try:
        sources = json.loads(result.stdout)
        if not isinstance(sources, list):
            raise ValueError("expected a source list")
        devices = []
        for source in sources:
            name = source["name"]
            if not isinstance(name, str) or not name:
                raise ValueError("missing source name")
            monitor = source.get("monitor_of_sink", source.get("monitor_source"))
            is_monitor = (monitor not in (None, "", 4294967295, "4294967295")
                          or source.get("properties", {}).get("device.class") == "monitor"
                          or name.endswith(".monitor"))
            devices.append({"id": "pulse:" + name, "label": source.get("description") or name,
                            "kind": "loopback" if is_monitor else "mic"})
        return devices
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise CaptureError(f"Invalid pactl source JSON: {error}") from error


def open_stream(device_id: str):
    _check_tools()
    if not device_id.startswith("pulse:") or not device_id[6:] or "\0" in device_id:
        raise ValueError("Expected pulse:<source-name>")
    return _PulseStream(device_id[6:])


class _PulseStream:
    sample_rate = 48000
    channels = 1

    def __init__(self, name: str):
        self._close_lock = Lock()
        self._closed = False
        self._stderr = b""
        self._pending = queue.Queue(maxsize=100)
        self._ended = Event()
        self._error: CaptureError | None = None
        try:
            self._process = subprocess.Popen(
                ["parec", "--verbose", "--raw", "--format=s16le", "--rate=48000", "--channels=1",
                 "--latency-msec=20",
                 f"--device={name}"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL, bufsize=0, shell=False,
                env={**os.environ, "LC_ALL": "C"},
            )
        except OSError as error:
            raise CaptureError(f"Cannot start parec: {error}") from error
        self._drainer = Thread(target=self._drain_stderr, daemon=True, name="parec-stderr")
        self._drainer.start()
        self._reader = Thread(target=self._read_pcm, daemon=True, name="parec-pcm")
        self._reader.start()

    def _fail(self, error: CaptureError) -> None:
        if not self._closed and self._error is None:
            self._error = error
            try:
                if self._process.poll() is None:
                    self._process.terminate()
            except OSError:
                pass  # close() still waits/reaps and reports cleanup errors.

    def _drain_stderr(self) -> None:
        while chunk := self._process.stderr.read(4096):
            self._stderr = (self._stderr + chunk)[-8192:]
            if b"Stream overrun." in self._stderr or b"Stream moved to device " in self._stderr:
                self._fail(CaptureError("parec capture overrun or source moved: "
                                        + self._stderr.decode("utf-8", errors="replace").strip()))

    def _read_pcm(self) -> None:
        data = bytearray()
        try:
            while not self._closed:
                chunk = self._process.stdout.read(65536)
                if not chunk:
                    break
                data.extend(chunk)
                received_at = time.monotonic()
                while len(data) >= 1920:
                    # parec has no ADC timestamp; estimate from pipe arrival and buffered duration.
                    captured_at = received_at - len(data) / 96000
                    self._pending.put_nowait((bytes(data[:1920]), captured_at))
                    del data[:1920]
        except queue.Full:
            self._fail(CaptureError("parec audio backlog: consumer cannot keep up"))
        except (OSError, ValueError) as error:
            self._fail(CaptureError(f"Cannot read parec PCM: {error}"))
        finally:
            self._ended.set()

    def read(self) -> bytes:
        while not self._closed:
            if self._error is not None:
                raise self._error
            try:
                pcm, self.captured_at = self._pending.get(timeout=0.1)
                return pcm
            except queue.Empty:
                if self._ended.is_set():
                    self._drainer.join(timeout=1)
                    detail = self._stderr.decode("utf-8", errors="replace").strip()
                    raise CaptureError(f"parec ended (code {self._process.poll()}): {detail}")
        return b""

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self._process.poll() is None:
                    self._process.terminate()
                try:
                    self._process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=2)
            finally:
                self._reader.join(timeout=2)
                self._drainer.join(timeout=2)
                self._process.stdout.close()
                self._process.stderr.close()
