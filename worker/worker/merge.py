"""Rebuild one conversation from per-speaker segments.

Each segment file holds one speaker, so who-said-what is known; Whisper timestamps
are relative to the segment and get shifted by the segment's start in the meeting.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Utterance:
    speaker: str
    start: float  # seconds from the start of the meeting
    end: float
    text: str


def place_segment(speaker: str, offset_ms: int, pieces: Iterable[tuple[float, float, str]]) -> list[Utterance]:
    offset = offset_ms / 1000
    return [Utterance(speaker, offset + start, offset + end, text) for start, end, text in pieces if text]


def merge(utterances: Iterable[Utterance]) -> list[Utterance]:
    return sorted(utterances, key=lambda u: (u.start, u.speaker))


def format_transcript(utterances: Iterable[Utterance]) -> str:
    return "\n".join(f"[{_clock(u.start)}] {u.speaker}: {u.text}" for u in utterances)


def _clock(seconds: float) -> str:
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"
