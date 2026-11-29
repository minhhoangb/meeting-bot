import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from worker.personal.models import TranscriptEvent
from worker.personal.store import LocalStore


def event(utterance_id="a", revision=1, **changes):
    return TranscriptEvent(**{
        "seq": None, "utterance_id": utterance_id, "revision": revision,
        "source": "mic", "start_ms": 0, "end_ms": 1000,
        "text": "Cần kiểm tra", "status": "partial", **changes,
    })


def notes(seq, **changes):
    return {"topics": [], "applied_seq": seq, "final": False, **changes}


def test_creates_only_new_session_directories_under_selected_root(tmp_path):
    root = tmp_path / "Thư mục họp"
    first = LocalStore.create(root, "meeting-1", {"title": "Họp API"})
    second = LocalStore.create(root, "meeting-2", {})
    assert first.session_dir == root / "meeting-1"
    assert set(p.name for p in first.session_dir.iterdir()) == {
        "transcript.jsonl", "notes.md", "session.json",
    }
    first.save_notes("# Nội dung cũ", notes(0))
    with pytest.raises(FileExistsError):
        LocalStore.create(root, "meeting-1", {})
    assert (first.session_dir / "notes.md").read_text(encoding="utf-8") == "# Nội dung cũ"
    assert (second.session_dir / "transcript.jsonl").read_bytes() == b""


@pytest.mark.parametrize("session_id", ["", ".", "..", "../escape", "a/b", "a\\b", "C:escape"])
def test_rejects_session_paths_outside_new_child_directory(tmp_path, session_id):
    with pytest.raises(ValueError):
        LocalStore.create(tmp_path, session_id, {})
    assert list(tmp_path.iterdir()) == []


def test_replays_latest_revisions_in_time_and_source_order(tmp_path):
    store = LocalStore.create(tmp_path, "meeting", {})
    original = event(start_ms=2000, end_ms=3000)
    saved = store.append(original)
    assert saved.seq == 1
    assert original.seq is None
    store.append(event("b", source="remote"))
    store.append(event(revision=2, start_ms=2000, end_ms=3000, status="final", text="Kiểm tra API"))
    corrected = store.append(event(revision=3, start_ms=2000, end_ms=3000,
                                   status="correction", text="Kiểm tra trước khi triển khai"))
    assert corrected.seq == 4
    reopened = LocalStore(store.session_dir)
    assert [(e.utterance_id, e.revision, e.text) for e in reopened.replay()] == [
        ("b", 1, "Cần kiểm tra"), ("a", 3, "Kiểm tra trước khi triển khai"),
    ]
    assert reopened.append(event("c")).seq == 5


def test_rejects_assigned_seq_and_non_increasing_revisions_without_writing(tmp_path):
    store = LocalStore.create(tmp_path, "meeting", {})
    saved = store.append(event(revision=2))
    before = (store.session_dir / "transcript.jsonl").read_bytes()
    for invalid in [saved, event(revision=1), event(revision=2)]:
        with pytest.raises(ValueError):
            store.append(invalid)
    assert (store.session_dir / "transcript.jsonl").read_bytes() == before


def test_serializes_concurrent_events_and_assigns_unique_sequences(tmp_path):
    store = LocalStore.create(tmp_path, "meeting", {})
    with ThreadPoolExecutor(max_workers=4) as pool:
        saved = list(pool.map(lambda i: store.append(event(str(i))), range(20)))
    assert sorted(e.seq for e in saved) == list(range(1, 21))
    assert len(LocalStore(store.session_dir).replay()) == 20


@pytest.mark.parametrize("tail", [b'{"seq":', b'{"unfinished":"\xe1', b'{"seq":2}'])
def test_ignores_uncommitted_tail_and_repairs_it_before_next_append(tmp_path, tail):
    store = LocalStore.create(tmp_path, "meeting", {})
    store.append(event())
    journal = store.session_dir / "transcript.jsonl"
    with journal.open("ab") as stream:
        stream.write(tail)
    reopened = LocalStore(store.session_dir)
    assert len(reopened.replay()) == 1
    assert reopened.append(event("b")).seq == 2
    assert len(LocalStore(store.session_dir).replay()) == 2
    assert len(journal.read_text(encoding="utf-8").splitlines()) == 2


def test_rejects_corrupt_committed_journal_instead_of_skipping_it(tmp_path):
    store = LocalStore.create(tmp_path, "meeting", {})
    store.append(event())
    journal = store.session_dir / "transcript.jsonl"
    journal.write_bytes(journal.read_bytes() + b'not json\n{"incomplete":')
    with pytest.raises(ValueError, match="journal"):
        LocalStore(store.session_dir)


def test_updates_same_notes_file_and_checkpoint(tmp_path):
    store = LocalStore.create(tmp_path, "meeting", {"title": "Họp"})
    store.append(event())
    store.save_notes("# Bản đầu", notes(1))
    store.append(event(revision=2, status="final"))
    store.save_notes("# Ghi chú đã cập nhật", notes(2, final=True))
    assert (store.session_dir / "notes.md").read_text(encoding="utf-8") == "# Ghi chú đã cập nhật"
    metadata = json.loads((store.session_dir / "session.json").read_text(encoding="utf-8"))
    assert metadata["applied_seq"] == 2
    assert metadata["note_state"] == notes(2, final=True)
    assert metadata["metadata"]["title"] == "Họp"
    assert len(list(store.session_dir.glob("*.md"))) == 1
    with pytest.raises(ValueError):
        store.save_notes("stale", notes(1))
    with pytest.raises(ValueError):
        store.save_notes("future", notes(3))


@pytest.mark.parametrize("target", ["notes.md", "session.json"])
def test_replace_failure_keeps_previous_notes_and_checkpoint(tmp_path, monkeypatch, target):
    store = LocalStore.create(tmp_path, "meeting", {})
    store.append(event())
    store.save_notes("# Đã lưu", notes(1))
    store.append(event("b"))
    previous = {name: (store.session_dir / name).read_bytes() for name in ["notes.md", "session.json"]}
    real_replace = os.replace

    def locked(source, destination):
        if destination.name == target:
            raise PermissionError("file locked")
        return real_replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", locked)
        with pytest.raises(PermissionError):
            store.save_notes("# Mới", notes(2))
    for name, content in previous.items():
        assert (store.session_dir / name).read_bytes() == content
    assert set(p.name for p in store.session_dir.iterdir()) == set(previous) | {"transcript.jsonl"}
    store.save_notes("# Thử lại", notes(2))
    assert json.loads((store.session_dir / "session.json").read_text())["applied_seq"] == 2


def test_disk_full_keeps_committed_transcript_and_allows_retry(tmp_path, monkeypatch):
    store = LocalStore.create(tmp_path, "meeting", {})
    store.append(event())
    before = (store.session_dir / "transcript.jsonl").read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            store.append(event("b"))
    assert (store.session_dir / "transcript.jsonl").read_bytes() == before
    assert store.append(event("b")).seq == 2


def test_disk_full_while_staging_notes_preserves_all_saved_files(tmp_path, monkeypatch):
    store = LocalStore.create(tmp_path, "meeting", {})
    store.append(event())
    store.save_notes("# Đã lưu", notes(1))
    previous = {p.name: p.read_bytes() for p in store.session_dir.iterdir()}
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            store.save_notes("# Mới", notes(1))
    assert {p.name: p.read_bytes() for p in store.session_dir.iterdir()} == previous


def test_preserves_recovery_copy_if_rollback_is_also_locked(tmp_path, monkeypatch):
    store = LocalStore.create(tmp_path, "meeting", {})
    store.save_notes("# Bản tốt", notes(0))
    real_replace = os.replace
    notes_replaced = False

    def locked(source, destination):
        nonlocal notes_replaced
        if destination.name == "session.json" or notes_replaced:
            raise PermissionError("file locked")
        real_replace(source, destination)
        notes_replaced = True

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(OSError, match="recovery"):
        store.save_notes("# Mới", notes(0))
    backups = list(store.session_dir.glob(".notes.md-*.tmp"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "# Bản tốt"


def test_recovery_uses_journal_even_when_checkpoint_is_behind(tmp_path):
    store = LocalStore.create(tmp_path, "meeting", {})
    store.append(event())
    store.save_notes("# Đã lưu", notes(1))
    store.append(event(revision=2, status="correction", text="Quyết định mới"))
    (store.session_dir / "notes.md").write_text("# Lượt chưa checkpoint", encoding="utf-8")
    recovered = LocalStore(store.session_dir)
    assert recovered.replay()[0].text == "Quyết định mới"
    recovered.save_notes("# Dựng lại từ transcript", notes(2))
    assert json.loads((store.session_dir / "session.json").read_text())["applied_seq"] == 2


@pytest.mark.parametrize("changes", [
    {"source": "unknown"}, {"status": "unknown"}, {"revision": 0},
    {"start_ms": -1}, {"end_ms": -1}, {"utterance_id": ""}, {"text": None},
])
def test_rejects_invalid_transcript_events(changes):
    with pytest.raises(ValueError):
        event(**changes)


def test_refuses_credentials_in_session_metadata(tmp_path):
    with pytest.raises(ValueError):
        LocalStore.create(tmp_path, "meeting", {"api_key": "do-not-save"})
    assert list(tmp_path.iterdir()) == []
