import builtins
import importlib
import queue
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from worker.personal import capture
from worker.personal.models import AudioFrame


class FakeStream:
    sample_rate = 48000
    channels = 1

    def __init__(self):
        self.pending = queue.Queue()
        self.closed = False

    def read(self):
        item = self.pending.get(timeout=2)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            item, self.captured_at = item
        else:
            self.captured_at = time.monotonic() - len(item) / (2 * self.channels * self.sample_rate)
        return item

    def close(self):
        self.closed = True
        self.pending.put(b"")


class FakeBackend:
    def __init__(self):
        self.opened = []
        self.streams = []
        self.fail_mic = False

    def list_devices(self):
        return [
            {"id": "test:out", "label": "Headphones", "kind": "loopback"},
            {"id": "test:mic", "label": "Microphone", "kind": "mic"},
        ]

    def open_stream(self, device_id):
        if self.fail_mic and device_id == "test:mic":
            raise OSError("device disconnected")
        stream = FakeStream()
        self.opened.append(device_id)
        self.streams.append(stream)
        return stream


@pytest.fixture
def backend(monkeypatch):
    backend = FakeBackend()
    monkeypatch.setattr(capture, "_backend", lambda: backend)
    return backend


def receive(frames, count):
    deadline = time.monotonic() + 2
    while len(frames) < count and time.monotonic() < deadline:
        time.sleep(0.005)
    assert len(frames) >= count


def test_selected_sources_keep_pcm_format_and_session_timestamps(backend):
    frames = []
    recorder = capture.AudioCapture("test:out", "test:mic", frames.append)
    recorder.start()
    try:
        assert backend.opened == ["test:out", "test:mic"]
        backend.streams[0].pending.put(b"\x01\x00" * 960)
        backend.streams[1].pending.put(b"\x02\x00" * 960)
        receive(frames, 2)
        time.sleep(0.025)
        backend.streams[0].pending.put(b"\x03\x00" * 960)
        receive(frames, 3)
        remote = [f for f in frames if f.source == "remote"]
        mic = [f for f in frames if f.source == "mic"]
        assert remote[0].pcm == b"\x01\x00" * 960
        assert mic[0].pcm == b"\x02\x00" * 960
        assert remote[1].start_ms >= remote[0].start_ms + 20
        assert abs(remote[0].start_ms - mic[0].start_ms) < 100
        assert all(f.sample_rate == 48000 and f.channels == 1 for f in frames)
    finally:
        recorder.stop()
    assert all(s.closed for s in backend.streams)


def test_pause_closes_both_streams_and_resume_preserves_clock(backend):
    frames = []
    recorder = capture.AudioCapture("test:out", "test:mic", frames.append)
    recorder.start()
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    receive(frames, 1)
    recorder.pause()
    assert all(s.closed for s in backend.streams)
    count = len(frames)
    backend.streams[1].pending.put(b"\x02\x00" * 960)
    time.sleep(0.03)
    assert len(frames) == count
    recorder.resume()
    backend.streams[2].pending.put(b"\x03\x00" * 960)
    receive(frames, count + 1)
    assert frames[-1].start_ms >= 30
    recorder.stop()
    count = len(frames)
    time.sleep(0.025)
    assert len(frames) == count
    assert all(s.closed for s in backend.streams)
    with pytest.raises(RuntimeError):
        recorder.resume()


def test_optional_microphone_does_not_open_any_default(backend):
    recorder = capture.AudioCapture("test:out", None, lambda frame: None)
    recorder.start()
    recorder.stop()
    assert backend.opened == ["test:out"]


@pytest.mark.parametrize("output,mic", [
    ("test:missing", "test:mic"), ("test:mic", "test:out"),
    ("test:out", "test:out"), ("test:out", "test:missing"),
])
def test_invalid_or_wrong_kind_devices_fail_without_opening(backend, output, mic):
    with pytest.raises(ValueError):
        capture.AudioCapture(output, mic, lambda frame: None).start()
    assert backend.opened == []


def test_partial_start_failure_closes_already_opened_device(backend):
    backend.fail_mic = True
    recorder = capture.AudioCapture("test:out", "test:mic", lambda frame: None)
    with pytest.raises(OSError, match="disconnected"):
        recorder.start()
    assert backend.streams[0].closed
    recorder.stop()


def test_buffered_acquisition_times_survive_delayed_other_device_open(backend, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(capture, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    original = backend.open_stream

    def opened(device):
        stream = original(device)
        if device == "test:out":
            for i in range(10):
                stream.pending.put((b"\x01\x00" * 960, 100.0 + i * 0.02))
        else:
            clock[0] = 100.2
            stream.pending.put((b"\x02\x00" * 960, 100.2))
        return stream

    monkeypatch.setattr(backend, "open_stream", opened)
    frames = []
    recorder = capture.AudioCapture("test:out", "test:mic", frames.append)
    recorder.start()
    try:
        receive(frames, 11)
        remote = [f.start_ms for f in frames if f.source == "remote"]
        assert remote == [0, 20, 40, 60, 80, 100, 120, 140, 160, 180]
        assert [f.start_ms for f in frames if f.source == "mic"] == [200]
    finally:
        recorder.stop()


@pytest.mark.parametrize("failure", [OSError("overflow"), OSError("device lost")])
def test_reader_failure_is_visible_and_stops_both_sources(backend, failure):
    frames = []
    recorder = capture.AudioCapture("test:out", "test:mic", frames.append)
    recorder.start()
    backend.streams[0].pending.put(failure)
    deadline = time.monotonic() + 2
    while recorder.error is None and time.monotonic() < deadline:
        time.sleep(0.005)
    with pytest.raises(capture.CaptureError, match=str(failure)):
        recorder.check_error()
    with pytest.raises(capture.CaptureError, match=str(failure)):
        recorder.stop()
    assert all(s.closed for s in backend.streams)
    assert frames == []


def test_callback_failure_is_not_swallowed(backend):
    def broken(frame):
        raise ValueError("consumer backlog")

    recorder = capture.AudioCapture("test:out", None, broken)
    recorder.start()
    backend.streams[0].pending.put(b"\0\0" * 960)
    deadline = time.monotonic() + 2
    while recorder.error is None and time.monotonic() < deadline:
        time.sleep(0.005)
    with pytest.raises(capture.CaptureError, match="consumer backlog"):
        recorder.stop()


@pytest.mark.parametrize("changes", [
    {"source": "unknown"}, {"start_ms": -1}, {"sample_rate": 0},
    {"channels": 0}, {"pcm": b"\x00"}, {"channels": 2, "pcm": b"\0\0"},
])
def test_audio_frame_rejects_invalid_pcm_and_metadata(changes):
    with pytest.raises(ValueError):
        AudioFrame(**{"source": "mic", "start_ms": 0, "sample_rate": 48000,
                      "channels": 1, "pcm": b"\0\0", **changes})


def test_linux_import_never_loads_windows_dependency(monkeypatch):
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        assert name != "pyaudiowpatch"
        return original(name, *args, **kwargs)

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(builtins, "__import__", guarded)
    importlib.reload(capture)
    assert capture._backend().__name__.endswith("capture_linux")


def test_unsupported_platform_has_no_fallback(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(capture.CaptureError, match="Unsupported"):
        capture.list_devices()


def test_windows_dependency_is_excluded_by_linux_marker():
    from packaging.requirements import Requirement

    requirements = (Path(__file__).parents[1] / "requirements-personal.txt").read_text()
    packages = [Requirement(line) for line in requirements.splitlines() if not line.startswith("-r")]
    windows_audio = next(package for package in packages if package.name == "PyAudioWPatch")
    assert not windows_audio.marker.evaluate({"sys_platform": "linux"})
    assert windows_audio.marker.evaluate({"sys_platform": "win32"})
