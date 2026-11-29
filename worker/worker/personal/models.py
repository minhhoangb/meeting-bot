"""Transcript revisions shared by recognition, storage and note generation."""

from dataclasses import dataclass


@dataclass(frozen=True)
class TranscriptEvent:
    seq: int | None
    utterance_id: str
    revision: int
    source: str
    start_ms: int
    end_ms: int
    text: str
    status: str

    def __post_init__(self) -> None:
        if self.seq is not None and (type(self.seq) is not int or self.seq < 1):
            raise ValueError("seq must be a positive integer or None")
        if not isinstance(self.utterance_id, str) or not self.utterance_id.strip():
            raise ValueError("utterance_id must be nonempty")
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("revision must be a positive integer")
        if self.source not in ("mic", "remote"):
            raise ValueError("source must be mic or remote")
        if self.status not in ("partial", "final", "correction"):
            raise ValueError("invalid transcript status")
        if (type(self.start_ms) is not int or type(self.end_ms) is not int
                or self.start_ms < 0 or self.end_ms < self.start_ms):
            raise ValueError("invalid transcript timestamps")
        if not isinstance(self.text, str):
            raise ValueError("text must be a string")
