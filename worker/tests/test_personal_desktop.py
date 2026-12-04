import time
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")

@pytest.fixture
def app(monkeypatch, tmp_path):
    from worker.personal import desktop
    devices = [
        {"id": "out:1", "label": "Headphones", "kind": "loopback"},
        {"id": "out:2", "label": "Headphones", "kind": "loopback"},
        {"id": "mic:1", "label": "Microphone", "kind": "mic"},
    ]
    monkeypatch.setattr(desktop, "list_devices", lambda: devices)
    monkeypatch.setattr(desktop, "RecordingSession", FakeSession)
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Desktop display unavailable: {error}")
    root.withdraw()
    instance = desktop.MeetingApp(root)
    instance.folder.set(str(tmp_path))
    pump(instance)
    yield instance
    if not instance._destroyed:
        instance.close()
        pump(instance, closed=True)


class FakeSession:
    def __init__(self, directory, title, loopback_id, mic_id):
        self.directory = directory
        self.title = title
        self.loopback_id = loopback_id
        self.mic_id = mic_id
        self.elapsed = 1.0
        self.levels = {"remote": 0.3, "mic": 0.1}
        self.missing_sources = []
        self.calls = []
        self.backlog_seconds = 0
        self.events = []

    def transcript_snapshot(self):
        return len(self.events), self.events

    def notes_snapshot(self):
        return getattr(self, "note_state", {"markdown": "Chưa có ghi chú.", "status": "disabled",
            "message": "Chưa tạo ghi chú: chưa cấu hình LLM.", "applied_seq": 0, "final": False})

    def start(self):
        self.calls.append("start")

    def pause(self):
        self.calls.append("pause")

    def resume(self):
        self.calls.append("resume")

    def stop(self):
        self.calls.append("stop")

    def check_error(self):
        pass


def pump(app, closed=False):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            app.root.update()
        except tk.TclError:
            if closed:
                return
            raise
        if not app.busy:
            return
        time.sleep(0.01)
    pytest.fail("Desktop operation did not finish")


def test_launch_only_lists_devices_and_requires_explicit_selection(app):
    assert app.session is None
    assert app.state == "idle"
    assert app.loopback.get() == ""
    app.start()
    assert app.session is None
    assert "âm thanh" in app.message.get().lower()
    assert len(set(app.output_choices)) == 2


def prepare(app):
    app.title.set("Cuộc họp thử")
    app.loopback.set(next(iter(app.output_choices)))


def test_start_pause_resume_stop_keep_selection_and_controls_consistent(app):
    prepare(app)
    app.start()
    pump(app)
    session = app.session
    assert app.state == "recording"
    assert session.mic_id is None
    assert session.loopback_id == "out:1"
    assert app.output_combo.instate(["disabled"])
    app.toggle_pause()
    pump(app)
    assert app.state == "paused"
    app.toggle_pause()
    pump(app)
    assert app.state == "recording"
    app.stop()
    pump(app)
    assert app.session is None
    assert app.state == "completed"
    assert session.calls == ["start", "pause", "resume", "stop"]
    assert app.saved_directory == session.directory
    assert app.output_combo.instate(["readonly", "!disabled"])


def test_start_error_closes_session_and_keeps_actionable_error(app, monkeypatch):
    prepare(app)
    monkeypatch.setattr(FakeSession, "start", lambda self: (_ for _ in ()).throw(OSError("device removed")))
    stopped = []
    monkeypatch.setattr(FakeSession, "stop", lambda self: stopped.append(self.directory))
    app.start()
    pump(app)
    assert app.state == "error"
    assert app.session is None
    assert stopped
    assert "device removed" in app.message.get()
    assert app.saved_directory is None


def test_stop_error_never_reports_saved_success(app, monkeypatch):
    prepare(app)
    app.start()
    pump(app)
    monkeypatch.setattr(FakeSession, "stop", lambda self: (_ for _ in ()).throw(OSError("disk full")))
    app.stop()
    pump(app)
    assert app.state == "error"
    assert "disk full" in app.message.get()
    assert app.saved_directory is None


def test_missing_signal_warning_names_source_after_stopping(app):
    prepare(app)
    app.start()
    pump(app)
    app.session.missing_sources = ["remote"]
    app.stop()
    pump(app)
    assert "chưa nhận" in app.message.get().lower()
    assert "âm thanh cuộc họp" in app.message.get().lower()


def test_refresh_empty_devices_has_recovery_message(app, monkeypatch):
    from worker.personal import desktop
    monkeypatch.setattr(desktop, "list_devices", lambda: [])
    app.refresh_devices()
    pump(app)
    assert not app.output_choices
    assert app.loopback.get() == ""
    assert "làm mới" in app.message.get().lower()


def test_close_during_start_waits_then_stops_before_destroying(app, monkeypatch):
    calls = []

    def slow_start(session):
        time.sleep(0.05)
        calls.append("start")

    monkeypatch.setattr(FakeSession, "start", slow_start)
    monkeypatch.setattr(FakeSession, "stop", lambda self: calls.append("stop"))
    prepare(app)
    app.start()
    app.close()
    pump(app, closed=True)
    assert calls == ["start", "stop"]


def test_title_required_before_opening_capture(app):
    prepare(app)
    app.title.set("   ")
    app.start()
    assert app.session is None
    assert "tên cuộc họp" in app.message.get().lower()


def test_saved_directory_is_unique_and_beneath_selected_root(app):
    prepare(app)
    app.title.set("../../outside")
    app.start()
    pump(app)
    first = app.session.directory
    assert first.parent == Path(app.folder.get())
    app.stop()
    pump(app)
    app.start()
    pump(app)
    assert app.session.directory != first


def test_small_window_scrolls_controls_into_view_for_keyboard(app):
    app.root.geometry("780x500")
    app.root.deiconify()
    app.root.update()
    assert app.root.winfo_height() == 500
    assert app.canvas.bbox("all")[3] > app.canvas.winfo_height()
    app.start_button.focus_force()
    app.root.update()
    top = app.start_button.winfo_rooty() - app.canvas.winfo_rooty()
    assert 0 <= top < app.canvas.winfo_height()
    assert top + app.start_button.winfo_height() <= app.canvas.winfo_height()


def test_live_silence_uses_recent_levels_even_after_earlier_signal(app):
    prepare(app)
    app.start()
    pump(app)
    app.session.levels = {"remote": 0, "mic": 0}
    time.sleep(0.1)
    app.root.update()
    assert "chưa có tín hiệu" in app.signal.get().lower()


def test_scrolling_source_field_does_not_change_selected_device(app):
    prepare(app)
    selected = app.loopback.get()
    app.output_combo.event_generate("<MouseWheel>", delta=-120)
    app.root.update()
    assert app.loopback.get() == selected


def test_window_records_real_wavs_with_fake_audio_backend(app, monkeypatch):
    import wave
    from test_personal_capture import FakeBackend
    from worker.personal import capture, desktop
    from worker.personal.recording import RecordingSession
    from test_personal_asr import ScriptedWords

    backend = FakeBackend()
    monkeypatch.setattr(capture, "_backend", lambda: backend)
    monkeypatch.setattr(desktop, "list_devices", backend.list_devices)
    from functools import partial
    monkeypatch.setattr(desktop, "RecordingSession", partial(RecordingSession, note_model=None, transcriber=ScriptedWords(
        [(0, .01, "cuộc họp")], [(0, .01, "microphone")])))
    app.refresh_devices()
    pump(app)
    app.loopback.set(next(iter(app.output_choices)))
    app.microphone.set(next(label for label, device in app.mic_choices.items() if device))
    app.start()
    pump(app)
    directory = app.session.directory
    backend.streams[0].pending.put(b"\x01\x00" * 960)
    backend.streams[1].pending.put(b"\x02\x00" * 960)
    deadline = time.monotonic() + 2
    while app.session.missing_sources and time.monotonic() < deadline:
        app.root.update()
        time.sleep(0.01)
    assert app.session.missing_sources == []
    app.toggle_pause()
    pump(app)
    assert all(stream.closed for stream in backend.streams)
    app.stop()
    pump(app)
    assert app.state == "completed"
    for source, sample in [("remote", b"\x01\x00"), ("mic", b"\x02\x00")]:
        with wave.open(str(directory / f"{source}.wav"), "rb") as saved:
            assert saved.readframes(960) == sample * 960
    assert "cuộc họp" in app.transcript.get("1.0", "end")
    assert "microphone" in app.transcript.get("1.0", "end")


def test_transcript_revisions_replace_text_and_backlog_is_visible(app):
    from worker.personal.models import TranscriptEvent
    prepare(app)
    app.start()
    pump(app)
    session = app.session
    session.events = [TranscriptEvent(1, "remote-1", 1, "remote", 0, 1000, "cần kiểm tra", "partial")]
    session.backlog_seconds = 15
    time.sleep(.1)
    app.root.update()
    assert "cần kiểm tra" in app.transcript.get("1.0", "end")
    assert "tạm" in app.transcript.get("1.0", "end").lower()
    assert "15" in app.processing.get()
    session.events = [TranscriptEvent(2, "remote-1", 2, "remote", 0, 2000, "cần kiểm tra trước khi triển khai", "final")]
    session.transcript_snapshot = lambda: (2, session.events)
    app.stop()
    pump(app)
    text = app.transcript.get("1.0", "end")
    assert text.count("cần kiểm tra") == 1
    assert "trước khi triển khai" in text
    assert "Âm thanh cuộc họp" in text


def test_slow_stop_keeps_ui_polling_and_displays_final_events(app, monkeypatch):
    from threading import Event
    from worker.personal.models import TranscriptEvent
    entered, release = Event(), Event()

    def slow_stop(session):
        entered.set()
        assert release.wait(3)
        session.events = [TranscriptEvent(1, "mic-1", 1, "mic", 0, 1000, "câu cuối", "final")]

    monkeypatch.setattr(FakeSession, "stop", slow_stop)
    prepare(app)
    app.start()
    pump(app)
    app.stop()
    try:
        assert entered.wait(1)
        tick = []
        app.root.after(1, lambda: tick.append(True))
        time.sleep(.02)
        app.root.update()
        assert tick == [True]
        assert app.busy
    finally:
        release.set()
    pump(app)
    assert "câu cuối" in app.transcript.get("1.0", "end")


def test_notes_status_and_last_good_notes_remain_visible_after_stop(app):
    prepare(app)
    app.start()
    pump(app)
    app.session.note_state = {"markdown": "# API\n\n- Chưa chốt lịch. Nguồn: a@2",
        "status": "error", "message": "Không tạo được ghi chú; giữ bản tốt gần nhất.",
        "applied_seq": 2, "final": False}
    time.sleep(.1)
    app.root.update()
    assert "Chưa chốt lịch" in app.notes.get("1.0", "end")
    assert "giữ bản tốt" in app.notes_processing.get()
    app.stop()
    pump(app)
    assert "Chưa chốt lịch" in app.notes.get("1.0", "end")
    assert "giữ bản tốt" in app.notes_processing.get()


def test_external_llm_disclosure_is_shown_before_start(app):
    assert "LLM" in app.ai_notice.cget("text")
    assert "bên ngoài" in app.ai_notice.cget("text")
