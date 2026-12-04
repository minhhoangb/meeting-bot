import json
import time
from threading import Event

import pytest

from worker.personal.models import TranscriptEvent
from worker.personal.store import LocalStore
from test_personal_asr import ScriptedWords, frame


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        time.sleep(.005)
    assert predicate()


def pipeline(tmp_path, model, **kwargs):
    from worker.personal.transcription import LiveTranscription
    store = LocalStore.create(tmp_path, "new", {"title": "Test"})
    return LiveTranscription(store, model, **kwargs), store


def test_threaded_pipeline_persists_before_display_and_flushes_tail(tmp_path):
    live, store = pipeline(tmp_path, ScriptedWords([(0, .2, "câu cuối")]))
    live.start()
    live.submit(frame(seconds=.3))
    live.stop()
    assert live.error is None
    version, visible = live.snapshot()
    assert version >= 1
    assert visible == store.replay()
    assert visible[0].status == "final"
    assert visible[0].seq is not None
    assert live.backlog_seconds == 0
    assert not live._thread.is_alive()


def test_slow_model_does_not_block_submit_and_backlog_is_explicit(tmp_path):
    entered, release = Event(), Event()

    class Slow:
        def transcribe_words(self, path, initial_prompt=""):
            entered.set()
            assert release.wait(3)
            return [(0, 1, "xong")]

    live, store = pipeline(tmp_path, Slow(), max_backlog_seconds=4)
    live.start()
    try:
        live.submit(frame())
        assert entered.wait(2)
        begin = time.monotonic()
        live.submit(frame(2000))
        assert time.monotonic() - begin < .1
        assert live.backlog_seconds == 4
        with pytest.raises(RuntimeError, match="hàng đợi"):
            live.submit(frame(4000))
    finally:
        release.set()
        live.stop()
    assert live.error is not None
    assert not live._thread.is_alive()
    assert store.replay()[-1].status == "final"


@pytest.mark.parametrize("failure", ["model", "storage"])
def test_failure_is_visible_and_unpersisted_text_is_never_displayed(tmp_path, monkeypatch, failure):
    model = ScriptedWords([(0, 1, "đã lưu")], RuntimeError("model broken"))
    live, store = pipeline(tmp_path, model)
    live.start()
    live.submit(frame())
    wait_for(lambda: bool(store.replay()))
    if failure == "storage":
        model.results = iter([[(0, 1, "chưa lưu")]])
        monkeypatch.setattr(store, "append", lambda e: (_ for _ in ()).throw(OSError("disk full")))
    live.submit(frame(2000))
    wait_for(lambda: live.error is not None)
    live.stop()
    assert ("disk full" if failure == "storage" else "model broken") in str(live.error)
    assert live.snapshot()[1][0].text == "đã lưu"
    assert LocalStore(store.session_dir).replay()[0].text == "đã lưu"


def test_pause_boundary_flushes_before_resume_and_preserves_clock(tmp_path):
    live, store = pipeline(tmp_path, ScriptedWords([(0, .2, "trước")], [(0, .2, "sau")]))
    live.start()
    live.submit(frame(seconds=.3))
    live.boundary()
    live.submit(frame(15000, seconds=.3))
    live.stop()
    saved = store.replay()
    assert [e.text for e in saved] == ["trước", "sau"]
    assert [e.start_ms for e in saved] == [0, 15000]
    assert all(e.status == "final" for e in saved)


def test_store_recording_status_does_not_erase_journal_or_notes_checkpoint(tmp_path):
    store = LocalStore.create(tmp_path, "new", {"title": "Test"})
    saved = store.append(TranscriptEvent(None, "remote-1", 1, "remote", 0, 1000, "nội dung", "final"))
    store.save_notes("# Ghi chú tốt", {"applied_seq": saved.seq, "topics": [], "final": False})
    store.update_recording({"status": "completed", "audio_retained": True})
    reopened = LocalStore(store.session_dir)
    assert reopened.replay() == [saved]
    data = json.loads((store.session_dir / "session.json").read_text())
    assert data["metadata"]["status"] == "completed"
    assert data["recording"]["audio_retained"] is True
    assert data["applied_seq"] == 1
    assert data["note_state"]["applied_seq"] == 1
    assert (store.session_dir / "notes.md").read_text(encoding="utf-8") == "# Ghi chú tốt"


def test_display_is_bounded_but_journal_keeps_all_utterances(tmp_path):
    class Words:
        def transcribe_words(self, path, initial_prompt=""):
            return [(0, .05, "nội dung")]
    live, store = pipeline(tmp_path, Words())
    live.start()
    for index in range(205):
        live.submit(frame(index * 1000, seconds=.1))
        live.boundary()
    live.stop()
    assert live.error is None
    assert len(live.snapshot()[1]) == 200
    assert len(store.replay()) == 205
    assert live.snapshot()[1][0].start_ms == 5000
