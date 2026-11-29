"""HTTP API called by the bot after a meeting ends.

Run from the worker folder: uvicorn worker.app:create_app --factory --port 8001
"""

from __future__ import annotations

import json
import re

from fastapi import FastAPI, HTTPException

from worker.config import Settings
from worker.merge import format_transcript, merge, place_segment
from worker.minutes import OpenAICompatibleSummarizer, Summarizer, fallback_body, render_minutes
from worker.transcribe import Transcriber, WhisperTranscriber

# Matches the ids the bot creates ("1764900000000-a1b2c3"); also blocks path traversal.
SESSION_ID_RE = re.compile(r"\d+-[0-9a-f]{6}")


def create_app(
    settings: Settings | None = None,
    transcriber: Transcriber | None = None,
    summarizer: Summarizer | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    transcriber = transcriber or WhisperTranscriber(settings.whisper_model)
    if summarizer is None and settings.llm_api_key and settings.llm_base_url and settings.llm_model:
        summarizer = OpenAICompatibleSummarizer(settings.llm_base_url, settings.llm_api_key, settings.llm_model)

    app = FastAPI(title="meeting-bot worker")

    # A plain (sync) endpoint so FastAPI runs the CPU-heavy transcription in a worker thread.
    @app.post("/sessions/{session_id}/process")
    def process_session(session_id: str) -> dict[str, str]:
        if not SESSION_ID_RE.fullmatch(session_id):
            raise HTTPException(status_code=400, detail="invalid session id")
        session_dir = settings.data_dir / "sessions" / session_id
        manifest_path = session_dir / "manifest.json"
        if not manifest_path.is_file():
            raise HTTPException(status_code=404, detail="session not found")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        names: dict[str, str] = manifest.get("participants", {})
        utterances = []
        for segment in manifest["segments"]:
            pieces = transcriber.transcribe(session_dir / segment["file"])
            speaker = names.get(segment["userId"], segment["userId"])
            utterances += place_segment(speaker, segment["startMs"], pieces)

        transcript = format_transcript(merge(utterances))
        participants = list(names.values())
        if not transcript:
            body = "Không nhận dạng được lời nói nào trong cuộc họp."
        elif summarizer is None:
            body = fallback_body(transcript)
        else:
            body = summarizer.summarize(transcript, participants)
        return {
            "session_id": session_id,
            "transcript": transcript,
            "minutes_markdown": render_minutes(manifest["startedAt"], participants, body),
        }

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app
