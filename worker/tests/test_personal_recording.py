import json
import time
import wave

import pytest

from worker.personal import capture
from worker.personal.models import AudioFrame
from test_personal_capture import FakeBackend


def session_type():
    from worker.personal.recording import RecordingSession
    return RecordingSession


@pytest.fixture
def backend(monkeypatch):
    backend = FakeBackend()
    monkeypatch.setattr(capture, "_backend", lambda: backend)
    return backend


def wait_for(predicate):
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert predicate()


def test_records_sources_and_finalizes_metadata(backend, tmp_path):
    directory = tmp_path / "new"
    session = session_type()(directory, "Họp sản phẩm", "test:out", "test:mic")
    session.start()
    try:
        backend.streams[0].pending.put(b"\x00\x40" * 960)
        backend.streams[1].pending.put(b"\x00\x20" * 960)
        wait_for(lambda: not session.missing_sources)
        assert session.levels["remote"] == pytest.approx(0.5)
    finally:
        session.stop()
    for source, pcm in [("remote", b"\x00\x40"), ("mic", b"\x00\x20")]:
        with wave.open(str(directory / f"{source}.wav"), "rb") as saved:
            assert (saved.getnchannels(), saved.getframerate(), saved.getsampwidth()) == (1, 48000, 2)
            assert saved.readframes(960) == pcm * 960
    metadata = json.loads((directory / "session.json").read_text(encoding="utf-8"))
    assert metadata["title"] == "Họp sản phẩm"
    assert metadata["status"] == "completed"
    assert all(s.closed for s in backend.streams)
    assert not session._writer.is_alive()


def test_existing_directory_never_opens_devices_or_overwrites(backend, tmp_path):
    (tmp_path / "session.json").write_text("keep")
    session = session_type()(tmp_path, "Title", "test:out", None)
    with pytest.raises(FileExistsError):
        session.start()
    assert (tmp_path / "session.json").read_text() == "keep"
    assert backend.opened == []


def test_pause_closes_sources_resume_appends_and_timer_excludes_pause(backend, tmp_path):
    session = session_type()(tmp_path / "new", "Title", "test:out", None)
    session.start()
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    wait_for(lambda: not session.missing_sources)
    session.pause()
    assert backend.streams[0].closed
    elapsed = session.elapsed
    time.sleep(0.03)
    assert session.elapsed == elapsed
    assert session.levels["remote"] == 0
    session.resume()
    backend.streams[1].pending.put(b"\x02\x00" * 960)
    wait_for(lambda: session._levels["remote"][0] == 2)
    session.stop()
    with wave.open(str(session.directory / "remote.wav"), "rb") as saved:
        assert saved.getnframes() == 1920
        assert saved.readframes(960) == b"\x01\x00" * 960
        assert saved.readframes(960) == b"\x02\x00" * 960
    assert all(s.closed for s in backend.streams)


def test_zero_signal_is_reported_without_claiming_speech(backend, tmp_path):
    session = session_type()(tmp_path / "new", "Title", "test:out", None)
    session.start()
    backend.streams[0].pending.put(b"\x00\x00" * 960)
    session.stop()
    assert session.missing_sources == ["remote"]


def test_partial_start_failure_closes_files_and_sources(backend, tmp_path):
    backend.fail_mic = True
    session = session_type()(tmp_path / "new", "Title", "test:out", "test:mic")
    with pytest.raises(OSError, match="disconnected"):
        session.start()
    assert all(s.closed for s in backend.streams)
    assert not session._writer.is_alive()
    assert json.loads((session.directory / "session.json").read_text())["status"] == "failed"


def test_writer_failure_is_visible_and_stopping_closes_capture(backend, tmp_path, monkeypatch):
    from worker.personal import recording
    session = session_type()(tmp_path / "new", "Title", "test:out", None)
    session.start()
    monkeypatch.setattr(recording.wave, "open", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    wait_for(lambda: session._writer_error is not None)
    with pytest.raises(capture.CaptureError, match="disk full"):
        session.check_error()
    with pytest.raises(capture.CaptureError, match="disk full"):
        session.stop()
    assert all(s.closed for s in backend.streams)
    assert not session._writer.is_alive()
    assert json.loads((session.directory / "session.json").read_text())["status"] == "failed"


def test_device_failure_preserves_partial_wav(backend, tmp_path):
    session = session_type()(tmp_path / "new", "Title", "test:out", None)
    session.start()
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    wait_for(lambda: not session.missing_sources)
    backend.streams[0].pending.put(OSError("disconnected"))
    wait_for(lambda: session._capture.error is not None)
    with pytest.raises(capture.CaptureError, match="disconnected"):
        session.stop()
    with wave.open(str(session.directory / "remote.wav"), "rb") as saved:
        assert saved.getnframes() == 960
    assert all(s.closed for s in backend.streams)


def test_format_change_on_resume_is_an_error(backend, tmp_path):
    session = session_type()(tmp_path / "new", "Title", "test:out", None)
    session.start()
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    wait_for(lambda: not session.missing_sources)
    session.pause()
    session.resume()
    backend.streams[1].sample_rate = 44100
    backend.streams[1].pending.put(b"\x01\x00" * 960)
    wait_for(lambda: session._writer_error is not None)
    with pytest.raises(capture.CaptureError, match="format"):
        session.stop()


def test_backlog_is_an_error_instead_of_dropping_frames(tmp_path):
    session = session_type()(tmp_path / "new", "Title", "test:out", None)
    frame = AudioFrame("remote", 0, 48000, 1, b"\x01\x00" * 960)
    for _ in range(session._pending.maxsize):
        session._enqueue(frame)
    with pytest.raises(capture.CaptureError, match="backlog"):
        session._enqueue(frame)


def test_resume_device_failure_can_still_be_stopped(backend, tmp_path):
    session = session_type()(tmp_path / "new", "Title", "test:out", "test:mic")
    session.start()
    session.pause()
    backend.fail_mic = True
    with pytest.raises(OSError, match="disconnected"):
        session.resume()
    session.stop()
    assert all(s.closed for s in backend.streams)


def test_metadata_write_failure_still_closes_resources(backend, tmp_path, monkeypatch):
    session = session_type()(tmp_path / "new", "Title", "test:out", None)
    session.start()
    monkeypatch.setattr(session, "_save_metadata", lambda status: (_ for _ in ()).throw(OSError("read only")))
    with pytest.raises(OSError, match="read only"):
        session.stop()
    assert all(s.closed for s in backend.streams)
    assert not session._writer.is_alive()
