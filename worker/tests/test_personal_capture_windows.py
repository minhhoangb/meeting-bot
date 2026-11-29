import sys
from types import SimpleNamespace

import pytest

from worker.personal import capture_windows as windows
from worker.personal.capture import CaptureError


class PortAudioStream:
    def __init__(self, callback):
        self.callback = callback
        self.active = False
        self.closed = False

    def start_stream(self):
        self.active = True

    def is_active(self):
        return self.active

    def stop_stream(self):
        self.active = False

    def close(self):
        self.closed = True


@pytest.fixture
def audio(monkeypatch):
    devices = [
        {"index": 0, "name": "MME mic", "hostApi": 0, "maxInputChannels": 1,
         "defaultSampleRate": 44100, "isLoopbackDevice": False},
        {"index": 1, "name": "WASAPI mic", "hostApi": 2, "maxInputChannels": 1,
         "defaultSampleRate": 44100, "isLoopbackDevice": False},
        {"index": 2, "name": "WASAPI Headphones", "hostApi": 2, "maxInputChannels": 0,
         "defaultSampleRate": 48000, "isLoopbackDevice": False},
        {"index": 3, "name": "WASAPI Headphones [Loopback]", "hostApi": 2, "maxInputChannels": 2,
         "defaultSampleRate": 48000, "isLoopbackDevice": True},
    ]
    instances = []

    class Audio:
        def __init__(self):
            self.terminated = False
            self.opened = []
            self.stream = None
            instances.append(self)

        def get_host_api_info_by_type(self, host):
            assert host == 13
            return {"index": 2}

        def get_device_count(self):
            return len(devices)

        def get_device_info_by_index(self, index):
            return devices[index]

        def open(self, **options):
            self.opened.append(options)
            self.stream = PortAudioStream(options["stream_callback"])
            return self.stream

        def terminate(self):
            self.terminated = True

    module = SimpleNamespace(PyAudio=Audio, paWASAPI=13, paInt16=8, paContinue=0, paAbort=2)
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", module)
    return instances


def test_lists_only_wasapi_inputs_and_actual_loopback(audio):
    assert windows.list_devices() == [
        {"id": "wasapi:1", "label": "WASAPI mic", "kind": "mic"},
        {"id": "wasapi:3", "label": "WASAPI Headphones [Loopback]", "kind": "loopback"},
    ]
    assert audio[-1].terminated


@pytest.mark.parametrize("device_id,rate,channels", [("wasapi:1", 44100, 1), ("wasapi:3", 48000, 2)])
def test_opens_exact_selected_input_with_native_format(audio, device_id, rate, channels):
    stream = windows.open_stream(device_id)
    pa = audio[-1]
    try:
        options = pa.opened[0]
        assert options["input"] is True
        assert options["input_device_index"] == int(device_id.split(":")[1])
        assert options["rate"] == rate
        assert options["channels"] == channels
        assert options["format"] == 8
        pcm = b"\x07\x00" * channels * (rate // 50)
        assert pa.stream.callback(pcm, rate // 50, {}, 0)[1] == 0
        assert stream.read() == pcm
        assert stream.sample_rate == rate and stream.channels == channels
    finally:
        stream.close()
    assert pa.stream.closed and not pa.stream.active and pa.terminated
    assert pa.stream.callback(b"\0\0", 1, {}, 0)[1] == 2


def test_portaudio_overflow_is_reported_instead_of_discarded(audio):
    stream = windows.open_stream("wasapi:3")
    pa = audio[-1]
    try:
        assert pa.stream.callback(b"\0" * 3840, 960, {}, 2)[1] == 2
        with pytest.raises(CaptureError, match="status|overflow"):
            stream.read()
    finally:
        stream.close()


def test_full_callback_queue_reports_backlog(audio):
    stream = windows.open_stream("wasapi:3")
    try:
        result = 0
        for _ in range(101):
            result = audio[-1].stream.callback(b"\0" * 3840, 960, {}, 0)[1]
        assert result == 2
        with pytest.raises(CaptureError, match="backlog"):
            stream.read()
    finally:
        stream.close()


def test_disconnected_device_is_not_mistaken_for_silence(audio):
    stream = windows.open_stream("wasapi:3")
    audio[-1].stream.active = False
    try:
        with pytest.raises(CaptureError, match="stopped|disconnect"):
            stream.read()
    finally:
        stream.close()


@pytest.mark.parametrize("device", ["pulse:abc", "wasapi:-1", "wasapi:999", "wasapi:0", "wasapi:2"])
def test_bad_or_non_wasapi_input_rejected_without_fallback(audio, device):
    with pytest.raises((ValueError, CaptureError)):
        windows.open_stream(device)
    assert all(pa.terminated for pa in audio)


def test_stream_open_error_releases_portaudio(audio, monkeypatch):
    import pyaudiowpatch

    def broken(self, **kwargs):
        raise OSError("microphone permission denied")

    monkeypatch.setattr(pyaudiowpatch.PyAudio, "open", broken)
    with pytest.raises(CaptureError, match="permission denied"):
        windows.open_stream("wasapi:1")
    assert audio[-1].terminated


def test_queued_pcm_keeps_acquisition_time_when_reader_is_delayed(audio, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(windows, "time", SimpleNamespace(monotonic=lambda: clock[0]), raising=False)
    stream = windows.open_stream("wasapi:3")
    try:
        audio[-1].stream.callback(b"\0" * 3840, 960,
                                 {"current_time": 10.0, "input_buffer_adc_time": 9.96}, 0)
        clock[0] = 100.2
        assert stream.read() == b"\0" * 3840
        assert stream.captured_at == pytest.approx(99.96)
    finally:
        stream.close()
