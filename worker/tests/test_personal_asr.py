import wave
from types import SimpleNamespace

import pytest

from worker.personal.models import AudioFrame


def frame(start=0, seconds=2, source="remote", rate=1000, channels=1):
    return AudioFrame(source, start, rate, channels, b"\x01\x00" * int(seconds * rate) * channels)


class ScriptedWords:
    def __init__(self, *results):
        self.results = iter(results)
        self.paths = []
        self.formats = []

    def transcribe_words(self, path, initial_prompt=""):
        self.paths.append(path)
        with wave.open(str(path), "rb") as audio:
            self.formats.append((audio.getframerate(), audio.getnchannels(), audio.getnframes()))
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


def rolling(model, events, **kwargs):
    from worker.personal.asr import RollingTranscriber
    return RollingTranscriber(model, events.append, **kwargs)


def test_partial_is_revised_under_same_id_then_final_on_flush():
    events = []
    model = ScriptedWords([(0, .4, "cần"), (.4, .9, "kiểm tra")],
                          [(0, .4, "cần"), (.4, .9, "kiểm tra"), (1, 3.5, "trước khi triển khai")])
    asr = rolling(model, events)
    asr.push(frame())
    assert events[-1].text == "cần kiểm tra"
    assert events[-1].status == "partial"
    asr.push(frame(2000))
    asr.flush()
    assert len({e.utterance_id for e in events}) == 1
    assert [e.revision for e in events] == list(range(1, len(events) + 1))
    assert events[-1].text == "cần kiểm tra trước khi triển khai"
    assert events[-1].status == "final"
    assert all(e.source == "remote" and e.seq is None for e in events)
    assert not any(path.exists() for path in model.paths)


def test_overlap_dedup_uses_time_and_keeps_real_repeated_phrase():
    events = []
    words = [(0, .4, "kiểm"), (.4, .8, "tra lại,"), (1, 1.4, "kiểm"), (1.4, 1.8, "tra lại.")]
    model = ScriptedWords(words, words, words + [(4, 5.5, "tiếp theo")])
    asr = rolling(model, events)
    asr.push(frame())
    asr.push(frame(2000))
    asr.push(frame(4000))
    asr.flush()
    latest = {e.utterance_id: e for e in events}
    assert " ".join(e.text for e in latest.values()) == "kiểm tra lại, kiểm tra lại. tiếp theo"
    assert all(e.status == "final" for e in latest.values())


def test_sources_are_separate_and_native_stereo_format_is_preserved():
    events = []
    model = ScriptedWords([(0, 1, "hai giọng cuộc họp")], [(0, 1, "microphone")])
    asr = rolling(model, events)
    asr.push(frame(source="remote", rate=48000, channels=2))
    asr.push(frame(source="mic", rate=44100))
    asr.flush()
    latest = {e.source: e for e in events}
    assert latest["remote"].text == "hai giọng cuộc họp"
    assert latest["mic"].text == "microphone"
    assert latest["remote"].utterance_id != latest["mic"].utterance_id
    assert model.formats == [(48000, 2, 96000), (44100, 1, 88200)]


def test_short_tail_is_decoded_and_gap_does_not_compress_timestamps():
    events = []
    model = ScriptedWords([(0, .2, "trước")], [(0, .2, "sau")])
    asr = rolling(model, events)
    asr.push(frame(seconds=.3))
    asr.push(frame(10000, seconds=.3))
    asr.flush()
    latest = list({e.utterance_id: e for e in events}.values())
    assert [e.text for e in latest] == ["trước", "sau"]
    assert [e.start_ms for e in latest] == [0, 10000]
    assert all(e.status == "final" for e in latest)


def test_model_error_keeps_prior_events_and_removes_temporary_wav():
    events = []
    model = ScriptedWords([(0, 1, "đã lưu")], RuntimeError("model broken"))
    asr = rolling(model, events)
    asr.push(frame())
    with pytest.raises(RuntimeError, match="model broken"):
        asr.push(frame(2000))
    assert events[0].text == "đã lưu"
    assert not any(path.exists() for path in model.paths)


def test_word_adapter_uses_word_timestamps_and_keeps_discord_api():
    from worker.transcribe import WhisperTranscriber
    calls = []

    class Model:
        def transcribe(self, path, **kwargs):
            calls.append(kwargs)
            word = SimpleNamespace(start=.1, end=.4, word=" chào")
            return iter([SimpleNamespace(start=0, end=1, text=" chào ", words=[word])]), None

    model = WhisperTranscriber()
    model._model = Model()
    assert model.transcribe_words("fake.wav", initial_prompt="trước") == [(.1, .4, "chào")]
    assert calls[-1]["word_timestamps"] is True
    assert calls[-1]["initial_prompt"] == "trước"
    assert model.transcribe("fake.wav") == [(0, 1, "chào")]
    assert "word_timestamps" not in calls[-1]


def test_continuous_speech_past_one_minute_has_no_lost_or_duplicated_words():
    class TimelineWords:
        sizes = []

        def transcribe_words(self, path, initial_prompt=""):
            with wave.open(str(path), "rb") as audio:
                size = audio.getnframes()
                import struct
                origin = struct.unpack("<h", audio.readframes(1))[0] - 1
            self.sizes.append(size)
            return [(i + .1, i + .7, f"t{origin + i}") for i in range(size // 1000)]

    model = TimelineWords()
    events = []
    asr = rolling(model, events)
    for second in range(65):
        import struct
        asr.push(AudioFrame("remote", second * 1000, 1000, 1, struct.pack("<h", second + 1) * 1000))
    asr.flush()
    latest = list({e.utterance_id: e for e in events}.values())
    assert " ".join(e.text for e in latest) == " ".join(f"t{i}" for i in range(65))
    assert all(e.status == "final" for e in latest)
    assert max(model.sizes) <= 30000


def test_empty_redecode_withdraws_partial_instead_of_finalizing_hallucination():
    events = []
    asr = rolling(ScriptedWords([(0, 1, "không chắc")], []), events)
    asr.push(frame())
    asr.push(frame(2000))
    asr.flush()
    assert events[-1].text == ""
    assert events[-1].status == "final"
    assert len({e.utterance_id for e in events}) == 1


@pytest.mark.parametrize("tail, expected", [
    ([(0, .8, "chào."), (.81, .85, "đi")], "chào. đi"),
    ([(.15, 1.65, "chào."), (3, 3.5, "tiếp")], "chào. tiếp"),
])
def test_committed_overlap_tolerates_jitter_without_deleting_short_new_words(tail, expected):
    events = []
    words = [(0, .8, "chào.")]
    asr = rolling(ScriptedWords(words, words, tail), events)
    asr.push(frame())
    asr.push(frame(2000))
    asr.push(frame(4000))
    asr.flush()
    latest = {e.utterance_id: e for e in events}
    assert " ".join(e.text for e in latest.values()) == expected


def test_revised_alignment_cannot_move_utterance_end_backwards_or_abort_asr():
    events = []
    asr = rolling(ScriptedWords([(.5, 1.8, "tạm")], [(.4, .45, "sửa")]), events)
    asr.push(frame())
    asr.push(frame(2000))
    asr.flush()
    assert events[-1].text == "sửa"
    assert events[-1].status == "final"
    assert [e.start_ms for e in events] == [500] * len(events)
    assert [e.end_ms for e in events] == [1800] * len(events)


@pytest.mark.parametrize("word", [(-1, .5, "bad"), (0, float("nan"), "bad"), (0, 10, "bad")])
def test_invalid_model_timestamps_fail_explicitly(word):
    asr = rolling(ScriptedWords([word]), [])
    with pytest.raises(ValueError, match="thời gian"):
        asr.push(frame())
