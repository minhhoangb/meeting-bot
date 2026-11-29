import json

import httpx
import pytest
from fastapi.testclient import TestClient

from worker.app import create_app
from worker.config import Settings
from worker.merge import format_transcript, merge, place_segment
from worker.minutes import OpenAICompatibleSummarizer, render_minutes

SESSION_ID = "1764900000000-a1b2c3"


class FakeTranscriber:
    def __init__(self, by_file):
        self.by_file = by_file

    def transcribe(self, audio_path):
        return self.by_file[audio_path.name]


class FakeSummarizer:
    def __init__(self):
        self.calls = []

    def summarize(self, transcript, participants):
        self.calls.append((transcript, participants))
        return "## Quyết định\n- Chốt deadline thứ Sáu"


@pytest.fixture
def session(tmp_path):
    session_dir = tmp_path / "sessions" / SESSION_ID
    session_dir.mkdir(parents=True)
    manifest = {
        "sessionId": SESSION_ID,
        "startedAt": "2026-12-01T12:00:00.000Z",
        "participants": {"1": "An", "2": "Bình"},
        "segments": [
            {"userId": "1", "file": "1-0.wav", "startMs": 0},
            {"userId": "2", "file": "2-4000.wav", "startMs": 4000},
            {"userId": "1", "file": "1-9000.wav", "startMs": 9000},
        ],
    }
    (session_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    transcriber = FakeTranscriber({
        "1-0.wav": [(0.0, 2.0, "Hôm nay mình chốt phần API.")],
        "2-4000.wav": [(0.5, 3.0, "Mình deploy xong trước thứ Sáu.")],
        "1-9000.wav": [(0.0, 1.0, "Ok, vậy chốt nhé.")],
    })
    return Settings(data_dir=tmp_path), transcriber


def test_segments_are_shifted_and_merged_in_time_order():
    utterances = merge(
        place_segment("Bình", 4000, [(0.5, 3.0, "B nói")]) + place_segment("An", 0, [(0.0, 2.0, "A nói")])
    )
    assert format_transcript(utterances) == "[00:00] An: A nói\n[00:04] Bình: B nói"


def test_long_meetings_show_hours():
    assert format_transcript(place_segment("An", 3_725_000, [(0.0, 1.0, "x")])) == "[1:02:05] An: x"


def test_process_builds_transcript_and_minutes(session):
    settings, transcriber = session
    summarizer = FakeSummarizer()
    client = TestClient(create_app(settings, transcriber, summarizer))

    response = client.post(f"/sessions/{SESSION_ID}/process")
    assert response.status_code == 200
    body = response.json()
    assert body["transcript"].splitlines() == [
        "[00:00] An: Hôm nay mình chốt phần API.",
        "[00:04] Bình: Mình deploy xong trước thứ Sáu.",
        "[00:09] An: Ok, vậy chốt nhé.",
    ]
    assert body["minutes_markdown"].startswith("# Biên bản họp – 01/12/2026 19:00")
    assert "Chốt deadline thứ Sáu" in body["minutes_markdown"]
    assert summarizer.calls[0][1] == ["An", "Bình"]


def test_without_llm_the_transcript_is_returned(session):
    settings, transcriber = session
    client = TestClient(create_app(settings, transcriber))
    body = client.post(f"/sessions/{SESSION_ID}/process").json()
    assert "Chưa cấu hình LLM" in body["minutes_markdown"]
    assert "Bình: Mình deploy xong" in body["minutes_markdown"]


@pytest.mark.parametrize(("session_id", "status"), [("abc", 400), ("1764900000000-A1B2C3", 400), ("..", 404), ("1764900000000-ffffff", 404)])
def test_rejects_bad_or_unknown_session_ids(session, session_id, status):
    settings, transcriber = session
    client = TestClient(create_app(settings, transcriber))
    assert client.post(f"/sessions/{session_id}/process").status_code == status


def test_openai_compatible_summarizer_sends_transcript():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": " ## Quyết định\n- X "}}]})

    summarizer = OpenAICompatibleSummarizer(
        "https://llm.example/v1/", "key", "some-model", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert summarizer.summarize("[00:00] An: chào", ["An"]) == "## Quyết định\n- X"
    assert seen["url"] == "https://llm.example/v1/chat/completions"
    assert "[00:00] An: chào" in seen["body"]["messages"][1]["content"]


def test_render_minutes_uses_vietnam_time():
    assert render_minutes("2026-12-01T17:30:00.000Z", [], "x").startswith("# Biên bản họp – 02/12/2026 00:30")
