"""Explicit, short WAV recording for checking mic and meeting playback by ear.

Run from worker/: python -m worker.personal.capture_check --help
"""

from __future__ import annotations

import argparse
import math
import queue
import struct
import sys
import time
import wave
from contextlib import ExitStack
from pathlib import Path

from worker.personal.capture import AudioCapture, CaptureError, list_devices


def _seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("seconds must be positive and finite")
    return seconds


def _record(args) -> int:
    pending = queue.Queue(maxsize=200)

    def enqueue(frame):
        try:
            pending.put_nowait(frame)
        except queue.Full as error:
            raise CaptureError("Audio check backlog: disk writer cannot keep up") from error

    recorder = AudioCapture(args.loopback, args.mic, enqueue)
    sources = ["remote"] + (["mic"] if args.mic is not None else [])
    peaks = dict.fromkeys(sources, 0)
    samples = dict.fromkeys(sources, 0)
    recordings = {}
    args.output.mkdir(parents=True, exist_ok=False)
    print(f"Loopback: {args.loopback}; microphone: {args.mic or '(off)'}", flush=True)
    print("Loopback records ALL audio played on the selected output. "
          "Use headphones; speak and play meeting audio during this check.", flush=True)
    with ExitStack() as files:
        def save(frame):
            if frame.source not in recordings:
                recording = files.enter_context(wave.open(str(args.output / f"{frame.source}.wav"), "wb"))
                recording.setnchannels(frame.channels)
                recording.setsampwidth(2)
                recording.setframerate(frame.sample_rate)
                recordings[frame.source] = recording
            recordings[frame.source].writeframes(frame.pcm)
            peaks[frame.source] = max(peaks[frame.source],
                                      max(abs(sample[0]) for sample in struct.iter_unpack("<h", frame.pcm)))
            samples[frame.source] += len(frame.pcm) // (2 * frame.channels)

        try:
            recorder.start()
            print(f"Recording for {args.seconds:g} seconds. Ctrl+C stops recording.", flush=True)
            deadline = time.monotonic() + args.seconds
            while time.monotonic() < deadline:
                recorder.check_error()
                try:
                    save(pending.get(timeout=min(0.05, max(0.001, deadline - time.monotonic()))))
                except queue.Empty:
                    pass
        finally:
            recorder.stop()
        while not pending.empty():
            save(pending.get_nowait())
    failed = False
    for source in sources:
        print(f"{source}: {samples[source]} samples, peak {peaks[source]}; {args.output / (source + '.wav')}")
        if peaks[source] == 0:
            print(f"No audio signal from {source}; check mute, routing and selected device.", file=sys.stderr)
            failed = True
    print("Listen to each WAV to confirm speech is clear; a signal alone does not verify intelligibility.")
    return 1 if failed else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--loopback", help="Exact loopback ID from --list-devices")
    parser.add_argument("--mic", help="Exact microphone ID (omit to check playback only)")
    parser.add_argument("--seconds", type=_seconds, default=5.0)
    parser.add_argument("--output", type=Path, help="New directory for diagnostic WAVs")
    args = parser.parse_args(argv)
    if not args.list_devices and (not args.loopback or args.output is None):
        parser.error("recording requires --loopback and --output")
    try:
        if args.list_devices:
            for device in list_devices():
                print(f"{device['kind']}\t{device['id']}\t{device['label']}")
            return 0
        return _record(args)
    except (OSError, ValueError, CaptureError) as error:
        print(f"Audio check failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Audio check stopped; partial WAVs remain in the selected directory.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
