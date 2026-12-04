import json
import time
from threading import Event

import pytest

from worker.personal.models import TranscriptEvent
from worker.personal.store import LocalStore


def event(uid, text, revision=1, status="final"):
    return TranscriptEvent(None, uid, revision, "remote", 0, 2000, text, status)


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        time.sleep(.005)
    assert predicate()


class GroupingModel:
    """External model double; the real worker, validator and files stay in use."""
    def __init__(self):
        self.inputs = []
        self.closed = False

    def generate(self, payload):
        self.inputs.append(payload)
        topics = {}
        registry = {t["title"]: t["id"] for t in payload["previous"]["topics"]}
        for e in payload["transcript"]:
            if e["status"] == "partial" or not e["text"]:
                continue
            title = e["text"].split(":")[0]
            topic = topics.setdefault(title, {"id": registry.get(title), "title": title, "items": []})
            topic["items"].append({"text": e["text"], "refs": [
                {"utterance_id": e["utterance_id"], "revision": e["revision"]}]})
        return {"topics": list(topics.values())}

    def close(self):
        self.closed = True


def updater(tmp_path, model=None, **kwargs):
    from worker.personal.notes import NoteUpdater
    store = LocalStore.create(tmp_path, "notes", {"title": "Test"})
    notes = NoteUpdater(store, model, debounce_ms=0, **kwargs)
    notes.start()
    return notes, store


def state(store):
    return store.notes_snapshot()[1]


def test_a_b_a_correction_rebuilds_same_topic_and_current_references(tmp_path):
    model = GroupingModel()
    notes, store = updater(tmp_path, model)
    try:
        notes.accept(event("a1", "API: cân nhắc thứ Sáu"))
        wait_for(lambda: state(store)["applied_seq"] == 1)
        topic_a = state(store)["topics"][0]["id"]
        notes.accept(event("b1", "UI: kiểm tra màu"))
        wait_for(lambda: state(store)["applied_seq"] == 2)
        notes.accept(event("a2", "API: chưa chốt lịch"))
        notes.accept(event("a1", "API: chuyển sang kiểm tra trước", revision=2, status="correction"))
        notes.flush(final=True)
        saved = state(store)
        assert saved["applied_seq"] == 4 and saved["final"]
        assert len(saved["topics"]) == 2
        assert saved["topics"][0]["id"] == topic_a
        markdown = (store.session_dir / "notes.md").read_text(encoding="utf-8")
        assert "thứ Sáu" not in markdown
        assert "chưa chốt lịch" in markdown and "a1@2" in markdown
        assert "a1@1" not in markdown
    finally:
        notes.stop()
    assert model.closed


def test_slow_model_is_single_flight_and_new_revisions_keep_persisting(tmp_path):
    entered, release = Event(), Event()
    class Slow(GroupingModel):
        def generate(self, payload):
            entered.set()
            assert release.wait(3)
            return super().generate(payload)
    model = Slow()
    notes, store = updater(tmp_path, model)
    try:
        notes.accept(event("a", "API: đầu"))
        assert entered.wait(1)
        started = time.monotonic()
        notes.accept(event("a", "API: sửa", revision=2))
        notes.accept(event("b", "UI: mới"))
        assert time.monotonic() - started < .2
        assert [e.text for e in store.replay()] == ["API: sửa", "UI: mới"]
        assert len(model.inputs) == 0
    finally:
        release.set()
        notes.stop()
    assert len(model.inputs) == 2
    assert state(store)["applied_seq"] == 3
    assert state(store)["final"]


def test_partial_is_context_only_then_final_revision_is_applied(tmp_path):
    model = GroupingModel()
    notes, store = updater(tmp_path, model)
    try:
        notes.accept(event("a", "API: nếu được thì thứ Sáu…", status="partial"))
        notes.flush()
        assert state(store)["topics"] == []
        assert model.inputs[-1]["transcript"][0]["status"] == "partial"
        notes.accept(event("a", "API: chưa chốt hạn", revision=2))
    finally:
        notes.stop()
    assert "chưa chốt hạn" in (store.session_dir / "notes.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("failure", ["model", "json", "evidence", "storage"])
def test_failures_preserve_last_good_notes_and_checkpoint_and_retry_on_stop(tmp_path, monkeypatch, failure):
    model = GroupingModel()
    notes, store = updater(tmp_path, model)
    notes.accept(event("a", "API: đã lưu"))
    wait_for(lambda: state(store)["applied_seq"] == 1)
    original = (store.session_dir / "notes.md").read_bytes()
    generate, save = model.generate, store.save_notes
    if failure == "model":
        monkeypatch.setattr(model, "generate", lambda p: (_ for _ in ()).throw(RuntimeError("secret-key")))
    elif failure == "json":
        monkeypatch.setattr(model, "generate", lambda p: "invalid JSON")
    elif failure == "evidence":
        monkeypatch.setattr(model, "generate", lambda p: {"topics": [{"id": None, "title": "API", "items": [
            {"text": "Bịa chủ sở hữu và hạn chót", "refs": [{"utterance_id": "a", "revision": 1}]}]}]})
    else:
        monkeypatch.setattr(store, "save_notes", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    notes.accept(event("a", "API: bản mới", revision=2))
    wait_for(lambda: notes.snapshot()["status"] == "error")
    assert "secret-key" not in notes.snapshot()["message"]
    assert "ghi chú" in notes.snapshot()["message"].lower()
    assert (store.session_dir / "notes.md").read_bytes() == original
    assert state(store)["applied_seq"] == 1
    assert store.replay()[0].revision == 2
    monkeypatch.setattr(model, "generate", generate)
    monkeypatch.setattr(store, "save_notes", save)
    notes.stop()
    assert state(store)["applied_seq"] == 2
    assert state(store)["final"]


def test_no_model_keeps_journal_and_discloses_notes_not_generated(tmp_path):
    notes, store = updater(tmp_path)
    notes.accept(event("a", "API: vẫn lưu"))
    notes.stop()
    assert len(store.replay()) == 1
    assert state(store)["applied_seq"] == 0
    assert notes.snapshot()["status"] == "disabled"
    assert "chưa" in notes.snapshot()["message"].lower()


def test_journal_failure_never_schedules_unpersisted_transcript(tmp_path, monkeypatch):
    model = GroupingModel()
    notes, store = updater(tmp_path, model)
    monkeypatch.setattr(store, "append", lambda e: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        notes.accept(event("a", "API: mất"))
    notes.stop()
    assert not model.inputs


def test_retired_topic_id_survives_correction_and_later_return(tmp_path):
    model = GroupingModel()
    notes, store = updater(tmp_path, model)
    try:
        notes.accept(event("a", "API: cần xem"))
        notes.flush()
        identity = state(store)["topics"][0]["id"]
        notes.accept(event("a", "", revision=2, status="correction"))
        notes.flush()
        assert state(store)["topics"] == []
        notes.accept(event("b", "API: quay lại"))
    finally:
        notes.stop()
    assert state(store)["topics"][0]["id"] == identity


@pytest.mark.parametrize("change", ["stale", "partial", "invented", "unknown-topic", "owner", "cut-negation"])
def test_model_output_cannot_publish_unbacked_claims(change, tmp_path):
    from worker.personal.notes import build_note_state
    store = LocalStore.create(tmp_path, "validate", {})
    saved = store.append(event("a", "API: chưa chốt thứ Sáu", revision=2))
    output = {"topics": [{"id": None, "title": "API", "items": [{"text": saved.text,
        "refs": [{"utterance_id": "a", "revision": 2}]}]}]}
    item = output["topics"][0]["items"][0]
    if change == "stale":
        item["refs"][0]["revision"] = 1
    elif change == "partial":
        saved = store.append(event("a", saved.text, revision=3, status="partial"))
        item["refs"][0]["revision"] = 3
    elif change == "invented":
        item["text"] = "API: chốt thứ Sáu"
    elif change == "unknown-topic":
        output["topics"][0]["id"] = "invented"
    elif change == "owner":
        item["owner"] = "Lan"
    else:
        item["text"] = "chốt thứ Sáu"
    with pytest.raises(ValueError):
        build_note_state([saved], None, output)


def test_checkpoint_replace_failure_rolls_back_real_notes_and_reports_error(tmp_path, monkeypatch):
    from worker.personal import store as storage
    notes, store = updater(tmp_path, GroupingModel())
    notes.accept(event("a", "API: tốt"))
    notes.flush()
    good_notes = (store.session_dir / "notes.md").read_bytes()
    good_session = (store.session_dir / "session.json").read_bytes()
    replace = storage.os.replace
    def fail_checkpoint(src, dst):
        if dst.name == "session.json":
            raise PermissionError("checkpoint locked")
        replace(src, dst)
    monkeypatch.setattr(storage.os, "replace", fail_checkpoint)
    notes.accept(event("a", "API: mới", revision=2))
    notes.flush()
    assert notes.snapshot()["status"] == "error"
    assert "checkpoint locked" in notes.snapshot()["message"]
    assert (store.session_dir / "notes.md").read_bytes() == good_notes
    assert (store.session_dir / "session.json").read_bytes() == good_session
    notes.stop()
    assert not notes._thread.is_alive()


def test_existing_http_client_sends_structured_latest_context_without_changing_discord():
    import httpx
    from worker.minutes import OpenAICompatibleSummarizer, SYSTEM_PROMPT
    from worker.personal.notes import MeetingNoteModel
    received = []
    def respond(request):
        received.append(json.loads(request.content))
        assert str(request.url) == "https://example.test/v1/chat/completions"
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"topics": []}'}}]})
    transport = httpx.MockTransport(respond)
    client = OpenAICompatibleSummarizer("https://example.test/v1", "fake-key", "fake-model", httpx.Client(transport=transport))
    model = MeetingNoteModel(client)
    assert model.generate({"transcript": [], "previous": {}, "final": True}) == {"topics": []}
    assert json.loads(received[0]["messages"][1]["content"])["final"]
    assert client.summarize("Discord transcript", ["Test"]) == '{"topics": []}'
    assert received[1]["messages"][0]["content"] == SYSTEM_PROMPT
    model.close()
    assert client.client.is_closed


def test_correction_moves_evidence_to_known_topic_without_stealing_original_id(tmp_path):
    from worker.personal.notes import build_note_state
    store = LocalStore.create(tmp_path, "identity", {})
    model = GroupingModel()
    a = store.append(event("a", "API: cần xem lại"))
    b = store.append(event("b", "UI: cần xem lại"))
    payload = {"transcript": [a.__dict__, b.__dict__], "previous": {"topics": []}}
    previous = build_note_state([a, b], None, model.generate(payload))
    corrected = store.append(event("a", "UI: cần xem lại", revision=2, status="correction"))
    payload = {"transcript": [corrected.__dict__, b.__dict__], "previous": previous}
    changed = build_note_state([corrected, b], previous, model.generate(payload))
    assert changed["topics"][0]["id"] == "topic-2"
    c = store.append(event("c", "API: quay lại"))
    payload = {"transcript": [corrected.__dict__, b.__dict__, c.__dict__], "previous": changed}
    returned = build_note_state([corrected, b, c], changed, model.generate(payload))
    assert {t["title"]: t["id"] for t in returned["topics"]} == {"API": "topic-1", "UI": "topic-2"}


def test_headings_cannot_turn_negative_evidence_into_a_decision(tmp_path):
    from worker.personal.notes import build_note_state, render_notes
    store = LocalStore.create(tmp_path, "heading", {})
    a = store.append(event("a", "API: chưa chốt thứ Sáu"))
    result = {"topics": [{"id": None, "title": "chốt thứ Sáu", "items": [{"text": a.text,
        "refs": [{"utterance_id": "a", "revision": 1}]}]}]}
    saved = build_note_state([a], None, result)
    headings = [line for line in render_notes(saved).splitlines() if line.startswith("## ")]
    assert headings == ["## Chủ đề topic-1"]
