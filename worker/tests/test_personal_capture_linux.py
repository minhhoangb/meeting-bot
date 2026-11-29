import io
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from worker.personal import capture_linux as linux
from worker.personal.capture import CaptureError


@pytest.fixture
def pulse(monkeypatch):
    monkeypatch.setattr(linux.shutil, "which", lambda name: "/usr/bin/" + name)

    def listing(argv, **kwargs):
        assert argv == ["pactl", "--format=json", "list", "sources"]
        assert kwargs.get("shell", False) is False
        return SimpleNamespace(stdout=json.dumps([
            {"index": 5, "name": "alsa_input.usb_mic", "description": "USB Mic",
             "monitor_of_sink": None, "properties": {"device.class": "sound"}},
            {"index": 6, "name": "alsa_output.headphones.monitor", "description": "Headphones monitor",
             "monitor_of_sink": "alsa_output.headphones", "properties": {"device.class": "monitor"}},
        ]))

    monkeypatch.setattr(linux.subprocess, "run", listing)


def test_lists_pulse_sources_by_name_and_kind(pulse):
    assert linux.list_devices() == [
        {"id": "pulse:alsa_input.usb_mic", "label": "USB Mic", "kind": "mic"},
        {"id": "pulse:alsa_output.headphones.monitor", "label": "Headphones monitor", "kind": "loopback"},
    ]


def test_pipewire_monitor_classification_without_suffix(pulse, monkeypatch):
    monkeypatch.setattr(linux.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=json.dumps([
        {"name": "custom.mix", "description": "Virtual sink", "monitor_of_sink": 0,
         "properties": {"device.class": "monitor"}},
        {"name": "bluez_input.headset", "description": "Headset", "monitor_of_sink": 4294967295,
         "properties": {"device.class": "sound"}},
    ])))
    assert [d["kind"] for d in linux.list_devices()] == ["loopback", "mic"]


def test_pactl_monitor_source_field_identifies_custom_monitor(pulse, monkeypatch):
    monkeypatch.setattr(linux.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=json.dumps([
        {"name": "virtual.capture", "description": "Mix", "monitor_source": "virtual.sink", "properties": {}},
        {"name": "usb.mic", "description": "Mic", "monitor_source": None, "properties": {}},
    ])))
    assert [d["kind"] for d in linux.list_devices()] == ["loopback", "mic"]


@pytest.mark.parametrize("missing", ["pactl", "parec"])
def test_missing_tools_explain_linux_requirements(monkeypatch, missing):
    monkeypatch.setattr(linux.shutil, "which", lambda name: None if name == missing else name)
    with pytest.raises(CaptureError, match=missing):
        linux.list_devices()


@pytest.mark.parametrize("output", ["not-json", "{}", '[{"description":"no name"}]'])
def test_bad_device_json_is_visible(pulse, monkeypatch, output):
    monkeypatch.setattr(linux.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=output))
    with pytest.raises(CaptureError, match="pactl"):
        linux.list_devices()


def test_unavailable_audio_session_is_visible(pulse, monkeypatch):
    def disconnected(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0], stderr="Connection refused")

    monkeypatch.setattr(linux.subprocess, "run", disconnected)
    with pytest.raises(CaptureError, match="Connection refused"):
        linux.list_devices()


class ShortPipe(io.BytesIO):
    def read(self, size=-1):
        return super().read(min(size, 13))


class Process:
    def __init__(self, pcm=b"\x07\x00" * 960, stderr=b"", stubborn=False):
        self.stdout = ShortPipe(pcm)
        self.stderr = io.BytesIO(stderr)
        self.returncode = None
        self.reaped = False
        self.stubborn = stubborn
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        if not self.stubborn:
            self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None and self.stubborn:
            raise subprocess.TimeoutExpired("parec", timeout)
        self.reaped = True
        return self.returncode


def test_short_pipe_reads_form_complete_pcm_and_close_reaps(pulse, monkeypatch):
    process = Process()
    seen = []

    def spawn(argv, **kwargs):
        seen.append(argv)
        assert kwargs.get("shell", False) is False
        assert kwargs["stderr"] == subprocess.PIPE
        return process

    monkeypatch.setattr(linux.subprocess, "Popen", spawn)
    stream = linux.open_stream("pulse:alsa_output.headphones.monitor")
    try:
        assert stream.sample_rate == 48000 and stream.channels == 1
        assert stream.read() == b"\x07\x00" * 960
    finally:
        stream.close()
    assert seen == [["parec", "--verbose", "--raw", "--format=s16le", "--rate=48000", "--channels=1",
                     "--latency-msec=20",
                     "--device=alsa_output.headphones.monitor"]]
    assert process.reaped
    assert process.stdout.closed and process.stderr.closed


def test_process_death_surfaces_stderr_and_drain_does_not_grow_unbounded(pulse, monkeypatch):
    process = Process(pcm=b"", stderr=b"x" * 100000 + b" device disconnected")
    process.returncode = 1
    monkeypatch.setattr(linux.subprocess, "Popen", lambda *a, **kw: process)
    stream = linux.open_stream("pulse:alsa_input.usb_mic")
    try:
        with pytest.raises(CaptureError, match="device disconnected"):
            stream.read()
    finally:
        stream.close()
    assert process.reaped


def test_close_kills_unresponsive_process_and_reaps(pulse, monkeypatch):
    process = Process(stubborn=True)
    monkeypatch.setattr(linux.subprocess, "Popen", lambda *a, **kw: process)
    stream = linux.open_stream("pulse:alsa_input.usb_mic")
    stream.close()
    stream.close()
    assert process.killed and process.reaped


def test_shell_characters_in_source_remain_one_argument(pulse, monkeypatch):
    seen = []
    monkeypatch.setattr(linux.subprocess, "Popen", lambda argv, **kw: seen.append(argv) or Process())
    stream = linux.open_stream("pulse:source;$(touch bad)")
    stream.close()
    assert seen[0][-1] == "--device=source;$(touch bad)"


def test_real_pipes_drain_large_stderr_and_unblock_on_close(pulse, monkeypatch):
    real_popen = subprocess.Popen
    processes = []
    script = (
        "import os, sys, time; "
        "sys.stderr.buffer.write(b'x'*100000); sys.stderr.flush(); "
        "pcm=b'\\x07\\x00'*960; "
        "[os.write(1, pcm[i:i+13]) for i in range(0,len(pcm),13)]; "
        "time.sleep(30)"
    )

    def spawn(argv, **kwargs):
        process = real_popen([sys.executable, "-u", "-c", script], **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(linux.subprocess, "Popen", spawn)
    stream = linux.open_stream("pulse:alsa_input.usb_mic")
    try:
        assert stream.read() == b"\x07\x00" * 960
    finally:
        stream.close()
    assert processes[0].poll() is not None
    assert processes[0].stdout.closed and processes[0].stderr.closed


@pytest.mark.parametrize("status", [b"Stream overrun.\n", b"Stream moved to device other_mic (7, not suspended).\n"])
def test_live_status_fails_without_waiting_for_process_exit(pulse, monkeypatch, status):
    process = Process(stderr=status)
    seen = []

    def spawn(argv, **kwargs):
        seen.append((argv, kwargs))
        return process

    monkeypatch.setattr(linux.subprocess, "Popen", spawn)
    stream = linux.open_stream("pulse:alsa_input.usb_mic")
    try:
        with pytest.raises(CaptureError, match="overrun|moved"):
            stream.read()
        assert "--verbose" in seen[0][0]
        assert seen[0][1]["env"]["LC_ALL"] == "C"
    finally:
        stream.close()
    assert process.reaped


def test_slow_consumer_reports_backlog_instead_of_losing_pcm(pulse, monkeypatch):
    process = Process()
    process.stdout = io.BytesIO(b"\x07\x00" * (960 * 1000))
    monkeypatch.setattr(linux.subprocess, "Popen", lambda *a, **kw: process)
    stream = linux.open_stream("pulse:alsa_input.usb_mic")
    try:
        assert stream._ended.wait(timeout=2)
        with pytest.raises(CaptureError, match="backlog"):
            stream.read()
    finally:
        stream.close()
    assert process.reaped
