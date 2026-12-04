import json
import time
import wave

import pytest

from worker.personal import capture
from worker.personal.models import AudioFrame
from test_personal_capture import FakeBackend
from test_personal_asr import ScriptedWords


def session_type():
    from functools import partial
    from worker.personal.recording import RecordingSession
    class Silent:
        def transcribe_words(self, path, initial_prompt=""):
            return []
    return partial(RecordingSession, transcriber=Silent(), note_model=None)


@pytest.fixture
def backend(monkeypatch):
    from worker.personal import recording
    monkeypatch.setattr(recording, "configured_note_model", lambda settings: None)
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
    assert metadata["metadata"]["title"] == "Họp sản phẩm"
    assert metadata["metadata"]["status"] == "completed"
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
    assert json.loads((session.directory / "session.json").read_text())["metadata"]["status"] == "failed"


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
    assert json.loads((session.directory / "session.json").read_text())["metadata"]["status"] == "failed"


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


def test_live_recording_journals_short_tail_on_pause_and_stop(backend, tmp_path):
    from worker.personal.recording import RecordingSession
    from worker.personal.store import LocalStore
    model = ScriptedWords([(0, .01, "trước")], [(0, .01, "sau")])
    session = RecordingSession(tmp_path / "live", "Title", "test:out", None, transcriber=model)
    session.start()
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    wait_for(lambda: not session.missing_sources)
    session.pause()
    wait_for(lambda: len(LocalStore(session.directory).replay()) == 1)
    assert LocalStore(session.directory).replay()[0].status == "final"
    session.resume()
    backend.streams[1].pending.put(b"\x02\x00" * 960)
    wait_for(lambda: session._levels["remote"][0] == 2)
    session.stop()
    saved = LocalStore(session.directory).replay()
    assert [e.text for e in saved] == ["trước", "sau"]
    assert all(e.status == "final" for e in saved)
    assert session.transcript_snapshot()[1] == saved
    assert all(s.closed for s in backend.streams)
    assert not session._live._thread.is_alive()
    assert not session._writer.is_alive()


@pytest.mark.parametrize("failure", ["model", "storage"])
def test_transcription_error_keeps_wav_and_failed_status(backend, tmp_path, monkeypatch, failure):
    from worker.personal.recording import RecordingSession
    from worker.personal.store import LocalStore
    model = ScriptedWords(RuntimeError("bad model")) if failure == "model" else ScriptedWords([(0, .01, "chưa lưu")])
    session = RecordingSession(tmp_path / "live", "Title", "test:out", None, transcriber=model)
    session.start()
    if failure == "storage":
        monkeypatch.setattr(session._store, "append", lambda e: (_ for _ in ()).throw(OSError("disk full")))
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    wait_for(lambda: not session.missing_sources)
    with pytest.raises(RuntimeError, match="bad model|disk full"):
        session.stop()
    assert LocalStore(session.directory).replay() == []
    metadata = json.loads((session.directory / "session.json").read_text())
    assert metadata["metadata"]["status"] == "failed"
    with wave.open(str(session.directory / "remote.wav"), "rb") as audio:
        assert audio.getnframes() == 960
    assert all(s.closed for s in backend.streams)


def test_pause_does_not_wait_on_full_queue_after_writer_failure(backend, tmp_path):
    from threading import Thread
    session = session_type()(tmp_path / "new", "Title", "test:out", None)
    # Reproduce the race without a real capture thread or a leaking blocked test thread.
    class ClosedCapture:
        def pause(self):
            pass
    session._capture = ClosedCapture()
    session._writer_error = OSError("disk full")
    sample = AudioFrame("remote", 0, 1000, 1, b"\x01\x00")
    for _ in range(session._pending.maxsize):
        session._pending.put_nowait(sample)
    errors = []
    def pause():
        try:
            session.pause()
        except Exception as error:
            errors.append(error)
    thread = Thread(target=pause, daemon=True)
    thread.start()
    thread.join(.2)
    hung = thread.is_alive()
    if hung:
        session._pending.get_nowait()
        thread.join(1)
    assert not hung
    assert errors and "disk full" in str(errors[0])


def test_notes_follow_pause_resume_and_stop_flushes_asr_first(backend, tmp_path):
    from worker.personal.recording import RecordingSession
    from test_personal_notes import GroupingModel
    model = GroupingModel()
    session = RecordingSession(tmp_path / "notes-flow", "Title", "test:out", None,
        transcriber=ScriptedWords([(0, .01, "API: trước")], [(0, .01, "UI: sau")]), note_model=model)
    session.start()
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    wait_for(lambda: not session.missing_sources)
    session.pause()
    wait_for(lambda: bool(session.transcript_snapshot()[1]))
    session.resume()
    backend.streams[1].pending.put(b"\x02\x00" * 960)
    wait_for(lambda: session._levels["remote"][0] == 2)
    session.stop()
    saved = json.loads((session.directory / "session.json").read_text(encoding="utf-8"))
    assert saved["note_state"]["final"]
    assert saved["applied_seq"] == max(e.seq for e in session.transcript_snapshot()[1])
    assert "API: trước" in session.notes_snapshot()["markdown"]
    assert "UI: sau" in session.notes_snapshot()["markdown"]
    assert model.closed and all(s.closed for s in backend.streams)
    assert not session._notes._thread.is_alive()


def test_failing_notes_never_stop_transcript_or_recording(backend, tmp_path):
    from worker.personal.recording import RecordingSession
    from test_personal_notes import GroupingModel
    class Failed(GroupingModel):
        def generate(self, payload):
            raise RuntimeError("offline")
    session = RecordingSession(tmp_path / "failed-notes", "Title", "test:out", None,
        transcriber=ScriptedWords([(0, .01, "API: vẫn lưu")]), note_model=Failed())
    session.start()
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    wait_for(lambda: not session.missing_sources)
    session.stop()
    assert session.transcript_snapshot()[1][0].text == "API: vẫn lưu"
    assert session.notes_snapshot()["status"] == "error"
    assert all(s.closed for s in backend.streams)


def test_slow_notes_allow_asr_journal_and_stop_closes_capture_before_waiting(backend, tmp_path):
    from threading import Event, Thread
    from worker.personal.recording import RecordingSession
    from test_personal_notes import GroupingModel
    entered, release = Event(), Event()
    class Slow(GroupingModel):
        def generate(self, payload):
            entered.set()
            assert release.wait(5)
            return super().generate(payload)
    model = Slow()
    session = RecordingSession(tmp_path / "slow-notes", "Title", "test:out", None,
        transcriber=ScriptedWords([(0, .01, "API: đầu")], [(0, .01, "API: cuối")]), note_model=model)
    session.start()
    stopped, errors = Event(), []
    def stop():
        try:
            session.stop()
        except Exception as error:
            errors.append(error)
        finally:
            stopped.set()
    thread = Thread(target=stop, daemon=True)
    try:
        backend.streams[0].pending.put(b"\x01\x00" * 960)
        wait_for(lambda: not session.missing_sources)
        session.pause()
        assert entered.wait(2)
        session.resume()
        backend.streams[1].pending.put(b"\x02\x00" * 960)
        wait_for(lambda: session._levels["remote"][0] == 2)
        session.pause()
        wait_for(lambda: len(session._store.replay()) == 2)
        session.check_error()
        thread.start()
        wait_for(lambda: all(s.closed for s in backend.streams))
        assert not stopped.is_set()
    finally:
        release.set()
        if thread.ident is None:
            thread.start()
        thread.join(3)
    assert stopped.is_set() and not errors
    assert session.notes_snapshot()["final"]
    assert "API: cuối" in session.notes_snapshot()["markdown"]
    assert model.closed
