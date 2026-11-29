import wave

import pytest

from worker.personal import capture, capture_check
from test_personal_capture import FakeBackend


@pytest.fixture
def backend(monkeypatch):
    backend = FakeBackend()
    original = backend.open_stream

    def opened(device):
        stream = original(device)
        value = b"\x01\x00" if device == "test:mic" else b"\x02\x00"
        stream.pending.put(value * 960)
        return stream

    monkeypatch.setattr(backend, "open_stream", opened)
    monkeypatch.setattr(capture, "_backend", lambda: backend)
    return backend


def test_audio_check_writes_both_sources_to_separate_wavs(backend, tmp_path, capsys):
    output = tmp_path / "check"
    assert capture_check.main(["--loopback", "test:out", "--mic", "test:mic",
                               "--seconds", "0.05", "--output", str(output)]) == 0
    for name, sample in [("mic", b"\x01\x00"), ("remote", b"\x02\x00")]:
        with wave.open(str(output / f"{name}.wav"), "rb") as recording:
            assert recording.getframerate() == 48000
            assert recording.getnchannels() == 1
            assert recording.getsampwidth() == 2
            assert recording.readframes(960) == sample * 960
    assert all(s.closed for s in backend.streams)
    assert "test:out" in capsys.readouterr().out


def test_audio_check_refuses_existing_output(backend, tmp_path):
    (tmp_path / "mic.wav").write_bytes(b"keep")
    assert capture_check.main(["--loopback", "test:out", "--output", str(tmp_path)]) == 1
    assert (tmp_path / "mic.wav").read_bytes() == b"keep"
    assert backend.opened == []


def test_list_devices_never_starts_recording(backend, capsys):
    assert capture_check.main(["--list-devices"]) == 0
    output = capsys.readouterr().out
    assert "test:out" in output and "test:mic" in output
    assert backend.opened == []


def test_missing_audio_is_reported_as_failed_check(backend, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(backend, "open_stream", lambda device: FakeBackend.open_stream(backend, device))
    assert capture_check.main(["--loopback", "test:out", "--seconds", "0.02",
                               "--output", str(tmp_path / "check")]) == 1
    assert "remote" in capsys.readouterr().err
    assert all(s.closed for s in backend.streams)
