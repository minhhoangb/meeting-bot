"""Speech-to-text. Comparing models (WER, speed, cost) is the core experiment of this
project, so anything with a `transcribe` method can be plugged in."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class Transcriber(Protocol):
    def transcribe(self, audio_path: Path) -> list[tuple[float, float, str]]:
        """Return (start_seconds, end_seconds, text) pieces for one audio file."""
        ...


class WhisperTranscriber:
    """faster-whisper on CPU with int8 weights, so it runs without a GPU."""

    def __init__(self, model_size: str = "small", language: str = "vi") -> None:
        self.model_size = model_size
        self.language = language
        self._model = None

    def _load(self):
        if self._model is None:
            from faster_whisper import WhisperModel  # heavy import, deferred until first use

            self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
        return self._model

    def transcribe(self, audio_path: Path) -> list[tuple[float, float, str]]:
        segments, _info = self._load().transcribe(str(audio_path), language=self.language, vad_filter=True)
        return [(s.start, s.end, s.text.strip()) for s in segments if s.text.strip()]

    def transcribe_words(self, audio_path: Path, initial_prompt: str = "") -> list[tuple[float, float, str]]:
        segments, _info = self._load().transcribe(
            str(audio_path), language=self.language, vad_filter=True,
            word_timestamps=True, initial_prompt=initial_prompt)
        return [(w.start, w.end, w.word.strip()) for s in segments
                for w in (s.words or []) if w.word.strip()]
