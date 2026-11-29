"""Transcript revisions shared by recognition, storage and note generation."""

from dataclasses import dataclass


@dataclass(frozen=True)
class AudioFrame:
    """PCM16 little-endian audio on the shared monotonic session clock."""

    source: str
    start_ms: int
    sample_rate: int
    channels: int
    pcm: bytes

    def __post_init__(self) -> None:
        if self.source not in ("mic", "remote"):
            raise ValueError("source must be mic or remote")
        if type(self.start_ms) is not int or self.start_ms < 0:
            raise ValueError("start_ms must be a nonnegative integer")
        if type(self.sample_rate) is not int or self.sample_rate < 1:
            raise ValueError("sample_rate must be positive")
        if type(self.channels) is not int or self.channels < 1:
            raise ValueError("channels must be positive")
        if not isinstance(self.pcm, bytes) or not self.pcm or len(self.pcm) % (2 * self.channels):
            raise ValueError("pcm must contain complete PCM16 sample frames")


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
