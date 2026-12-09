"""Bounded rolling Whisper windows. Only call from the single recognition worker."""

from __future__ import annotations

import math
import re
import tempfile
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

from worker.personal.models import AudioFrame, TranscriptEvent


@dataclass
class _Source:
    rate: int
    channels: int
    base_ms: float
    pcm: bytearray = field(default_factory=bytearray)
    decoded_bytes: int = 0
    previous: list = field(default_factory=list)
    committed_ms: int = -1
    committed_words: list = field(default_factory=list)
    current: TranscriptEvent | None = None
    counter: int = 0
    prompt: str = ""
    interval_seconds: float = 2.0

    @property
    def end_ms(self):
        return self.base_ms + len(self.pcm) * 1000 / (2 * self.channels * self.rate)


def _key(text):
    return re.sub(r"\W+", "", text.casefold())


class RollingTranscriber:
    def __init__(self, transcriber, on_event):
        self.transcriber = transcriber
        self.on_event = on_event
        self._sources: dict[str, _Source] = {}

    def push(self, frame: AudioFrame) -> None:
        state = self._sources.get(frame.source)
        if state is None:
            state = self._sources[frame.source] = _Source(frame.sample_rate, frame.channels, frame.start_ms)
        if (state.rate, state.channels) != (frame.sample_rate, frame.channels):
            raise ValueError("The audio format changed; please start a new session")
        if state.pcm and abs(frame.start_ms - state.end_ms) > 100:
            self._decode(frame.source, state, final=True)
            state.pcm.clear()
            state.decoded_bytes = 0
        if not state.pcm:
            state.base_ms = frame.start_ms
            state.committed_ms = -1
            state.committed_words = []
        # Even an unusually large input frame cannot overrun the rolling window.
        offset = 0
        capacity_bytes = 30 * state.channels * state.rate * 2
        while offset < len(frame.pcm):
            stride = max(1, round(state.interval_seconds * state.rate)) * state.channels * 2
            size = min(stride, len(frame.pcm) - offset, capacity_bytes - len(state.pcm))
            state.pcm.extend(frame.pcm[offset:offset + size])
            offset += size
            if len(state.pcm) - state.decoded_bytes >= stride or len(state.pcm) >= capacity_bytes:
                self._decode(frame.source, state)

    def flush(self) -> None:
        for source, state in self._sources.items():
            if state.pcm:
                self._decode(source, state, final=True)
                state.pcm.clear()
                state.decoded_bytes = 0

    def _emit(self, source, state, words, status):
        text = " ".join(word[2] for word in words)
        previous = state.current
        if not words and previous is None:
            return
        start = previous.start_ms if previous else words[0][0]
        end = max(start, words[-1][1], previous.end_ms if previous else 0) if words else previous.end_ms
        if previous and (previous.text, previous.end_ms, previous.status) == (text, end, status):
            return
        if previous is None:
            state.counter += 1
        event = TranscriptEvent(None, previous.utterance_id if previous else f"{source}-{state.counter}",
                                previous.revision + 1 if previous else 1,
                                source, start, end, text, status)
        self.on_event(event)
        state.current = event

    def _decode(self, source, state, final=False):
        if len(state.pcm) != state.decoded_bytes:
            started = time.perf_counter()
            with tempfile.TemporaryDirectory(prefix="meeting-asr-") as directory:
                path = Path(directory) / "window.wav"
                with wave.open(str(path), "wb") as audio:
                    audio.setnchannels(state.channels)
                    audio.setsampwidth(2)
                    audio.setframerate(state.rate)
                    audio.writeframes(state.pcm)
                raw = self.transcriber.transcribe_words(path, initial_prompt=state.prompt)
            # Leave headroom for both sources without replaying every short arrival.
            state.interval_seconds = max(2.0, min(12.0,
                (time.perf_counter() - started) * len(self._sources) * 1.25))
            words = []
            for start, end, text in raw:
                if not (math.isfinite(start) and math.isfinite(end) and 0 <= start <= end
                        and end * 1000 <= state.end_ms - state.base_ms + 100):
                    raise ValueError("The model returned invalid timestamps")
                start_ms = max(0, round(state.base_ms + start * 1000))
                end_ms = round(min(state.end_ms, state.base_ms + end * 1000))
                # Time/position dedup, never a global removal of repeated text.
                duplicate = any(
                    _key(text) == _key(old[2]) and
                    min(end_ms, old[1]) - max(start_ms, old[0]) >=
                    max(1, min(end_ms - start_ms, old[1] - old[0]) / 2)
                    for old in state.committed_words)
                if (not duplicate and (start_ms + end_ms) / 2 > state.committed_ms and text.strip()):
                    words.append((start_ms, end_ms, text.strip()))
            if any(a[0] > b[0] for a, b in zip(words, words[1:])):
                raise ValueError("The model returned words out of chronological order")
        else:
            words = state.previous

        agreed = 0
        for before, after in zip(state.previous, words):
            if _key(before[2]) != _key(after[2]) or abs(before[0] - after[0]) > 500:
                break
            agreed += 1
        cutoff = state.end_ms - 3000
        capacity = state.end_ms - state.base_ms >= 30000
        count = len(words) if final else 0
        if not final:
            for index, word in enumerate(words):
                if word[1] <= cutoff and (capacity or (index < agreed and word[2].endswith((".", "?", "!")))):
                    count = index + 1
        if count:
            self._emit(source, state, words[:count], "final")
            state.committed_ms = words[count - 1][1]
            state.committed_words = (state.committed_words + words[:count])[-100:]
            state.prompt = (state.prompt + " " + " ".join(w[2] for w in words[:count]))[-300:]
            state.current = None
        tail = words[count:]
        if final:
            if not words and state.current:
                self._emit(source, state, [], "final")
                state.current = None
            state.previous = []
        else:
            self._emit(source, state, tail, "partial")
            state.previous = tail
        state.decoded_bytes = len(state.pcm)
        if not final:
            # shortcut: a 30s capacity commit uses the latest hypothesis; tune on real speech.
            trim_end = cutoff if capacity else min(cutoff, state.committed_ms - 3000)
            trim_ms = max(0, trim_end - state.base_ms)
            samples = int(trim_ms * state.rate / 1000)
            trim_bytes = samples * 2 * state.channels
            del state.pcm[:trim_bytes]
            state.base_ms += samples * 1000 / state.rate
            state.decoded_bytes -= trim_bytes
