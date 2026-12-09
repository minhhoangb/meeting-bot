# meeting-bot

A personal meeting notes assistant, currently in development.

Agreed scope:

- Windows and Linux.
- Take notes while the user meets on Teams, Google Meet, Zoom, or Discord.
- Start and stop manually in the first version, saving to a dedicated local folder.
- Update notes continuously, preserve context, and group points about the same issue.

The English desktop interface records the microphone and meeting audio separately, transcribes incrementally, saves the transcript, and updates topic notes. The Discord bot operates separately.

## Personal desktop application

On Windows, open **`Start-MeetingBot.cmd`** in the project folder. Python >=3.11 with Tkinter and PyAudioWPatch is required. If the environment is not installed, run from the project folder:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r worker/requirements-personal.txt
.\Start-MeetingBot.cmd
```

On Linux desktops, Tkinter (usually the `python3-tk` package), `pactl`/`parec`, and an active PulseAudio or PipeWire + `pipewire-pulse` session are required. From `worker/`, use Python from the environment with the dependencies installed:

```sh
python -m worker.personal.desktop
```

1. Enter a meeting name, select the output playing the meeting audio, and optionally select a microphone to record your voice. The microphone is off by default; opening the application does not start recording.
2. Choose a recording folder and click **Begin recording**. Signal meters help identify silent sources; a signal does not guarantee clear speech.
3. Watch the **Live transcript**: provisional utterances are revised in place, with **Microphone / Meeting audio** source labels that do not infer speaker identities. The UI shows up to 200 recent utterances.
4. Watch **Topic notes** and the processing status. Use **Pause / Resume**; click **End recording** to stop capture, finalize the transcript, and update the final notes. Wait for completion, then click **Open folder** to inspect the files.

Keyboard shortcuts: **Alt+B** to begin, **Alt+T** to pause/resume, **Alt+K** to end, and **Alt+L** to refresh devices.

Each session creates a new folder containing `transcript.jsonl`, `notes.md`, `session.json`, and `remote.wav`/`mic.wav` for sources that received audio. The journal stores IDs and revisions; replay returns the latest revision (see the API example below). Notes update the same `notes.md`, with topic IDs, source utterance/revision references, and a checkpoint in `session.json`. Recording status is stored in `metadata.status` and `recording`.

To generate notes, configure all of `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL` in `.env` for an existing OpenAI-compatible API. **The transcript is sent to the selected LLM service, including provisional content as context; this external service receives that content. Saving files locally does not mean the AI runs offline.** Without this configuration, recording and transcript saving continue normally, and the UI clearly states that notes are unavailable.

AI selects and groups **complete, stable utterances verbatim** by topic, keeps IDs when an issue returns, and reconsiders transcript corrections. Provisional utterances provide context only; the AI does not infer conclusions, owners, or deadlines. Each point cites `utterance_id@revision`; shortened titles lacking sufficient context are replaced with a topic ID. Quotes and source titles retain the transcript's original language. These are selected quotations, not freely paraphrased notes. One LLM worker processes requests sequentially; new content is grouped for the next pass. Model, JSON, evidence, or storage errors preserve the last good notes and checkpoint; the UI reports errors or unapplied transcript content while the transcript continues to save. Stopping attempts to finalize notes against the latest transcript and then closes the LLM connection.

**WAV files are kept locally** and can be deleted manually when no longer needed. Resuming appends PCM without inserting silence; the journal preserves session timestamps, including pauses. Capture, ASR, or transcript storage errors preserve recorded data and display its location rather than reporting completion. Note errors are displayed separately and do not stop recording. Closing the window waits for capture to stop and for the transcript and notes to finalize.

Whisper runs locally (CPU/int8, Vietnamese), using `WHISPER_MODEL` from `.env`, defaulting to `small`. Install all of `requirements-personal.txt`; model weights may download on first use. Recognition uses a window of up to 30 seconds, starts after roughly 2 seconds of audio, then adapts the amount of new audio between passes to 2–12 seconds based on measured decode time and source count. It removes committed audio early while retaining 3 seconds of context. IDs, revisions, and word/timestamp alignment prevent duplicate window joins; this heuristic needs evaluation with real speech. The UI reports queued seconds; exceeding a combined 120-second queue across both sources stops with an error and keeps WAV files so an incomplete transcript is not hidden. Temporary ASR WAV files are removed after each pass.

Requirements pin PyAV 18.1.1 for compatibility with faster-whisper 1.2.1; PyAV 19 causes WAV decoding errors. Existing environments should rerun the requirements installation command above.

A Vietnamese optimization evaluation on December 10, 2026 reused the December 9 baseline: the same first 12 public [FLEURS](https://huggingface.co/datasets/google/fleurs) `vi_vn/test` clips (145.08 seconds, 351 reference tokens), `small` CPU/int8, and Intel i7-12700H. Two real-time file replays swapped microphone and meeting-audio inputs through the actual WAV writer, ASR, journal, and Tk widget. Playback lasted 81.84 seconds; both sources were active for 63.24 seconds. Models were warm and LLM notes were disabled.

| Measurement | Before | After |
|---|---:|---:|
| Processing RTF per combined audio second | 5.183–5.220 | 0.613–0.665 |
| Completion from playback start | 754.00–759.34 s | 96.11–103.52 s |
| Wait after playback ended | 672.16–677.50 s | 14.27–21.68 s |
| Model calls per replay | 75 | 22–23 |
| Observed peak audio backlog | 101.10–110.08 s | 21.90–23.42 s |
| Aggregate whitespace/syllable-token WER | 33.90–35.33% | 23.36% (82/351) |

**This is substantially faster, but sustained real-time performance with two sources is still unproven:** active processing required 1.086–1.178 times playback duration. Fewer repeated decodes and earlier removal of committed audio improved this sample; the same small dataset was used for tuning and evaluation. WER retains Vietnamese diacritics and number spelling. The baseline and optimized runs used identical model weights/library versions on different days; background load and temperature were uncontrolled. All clips have male voice labels and are read speech. Physical capture, natural meetings, LLM contention, Linux, and long sessions remain unmeasured. Local evidence, scripts, and limits are in `data/vi-evaluation/optimization-report.md` and `optimization-{a,b}.json`; baseline `report.md`/`result.json` are preserved. WAV/journal integrity and final revisions passed verification in both replays.

Loopback captures **all audio** on the selected output, including other applications. Use headphones to reduce echo. ASR and notes flows have been tested with fake components; real LLM quality and physical Linux devices still need separate validation. Native inference has no timeout or forced cancellation: devices close first, and the UI stays responsive while waiting for ASR at the end. The LLM uses the existing HTTP timeout (120 seconds per network operation); stopping waits for the current pass and the final pass. Each pass sends the entire latest transcript and topic registry; long sessions may exceed the provider's context window, reporting an error while preserving the last good version. If the process is killed, untranscribed content may exist only in WAV files; automatic audio retry/rebuild is not implemented.

## Session storage API and audio capture checks

Use the Python session storage API from `worker/`:

```python
from pathlib import Path
from worker.personal.models import TranscriptEvent
from worker.personal.store import LocalStore

store = LocalStore.create(Path.home() / "Meetings", "2026-11-29-api-meeting", {"title": "API meeting"})
saved = store.append(TranscriptEvent(None, "utterance-1", 1, "mic", 0, 2000, "Check the API", "final"))
store.save_notes("# Notes\n\n- Check the API\n", {"topics": [], "applied_seq": saved.seq, "final": False})
```

Change the `Meetings` path to choose where to save. Each new session creates its own `transcript.jsonl`, `notes.md`, and `session.json`; existing session names are rejected. Call `save_notes` to update the same document. Reopen with `LocalStore(store.session_dir)` and call `replay()` to retrieve the latest revision of each utterance. Use one writer instance per session.

Write errors are returned to the caller, and saved data is preserved. If restoring `notes.md` is also blocked, the error identifies the recovery copy kept on disk. After a process interruption, rebuild notes from the journal because the notes and checkpoint may not reflect the same update.

Run audio capture checks from `worker/`:

```sh
python -m pip install -r requirements-personal.txt
python -m worker.personal.capture_check --list-devices
python -m worker.personal.capture_check --loopback "wasapi:13" --mic "wasapi:12" --seconds 5 --output ../data/audio-check-1
```

Replace device IDs with those listed on your machine. Linux uses `pulse:<source-name>` for microphones and monitors and requires `pactl`/`parec` with PulseAudio or PipeWire + `pipewire-pulse`. The output folder must be new. Use headphones, speak, and play meeting audio during the test; listen to `mic.wav` and `remote.wav` separately. Loopback captures **all audio** from the selected output; speaker echo cancellation is not implemented. Diagnostic WAV files are kept; delete them after listening if no longer needed.

Shared API: `AudioCapture(loopback_id, mic_id, on_frame)` in `worker.personal.capture`, with `start/pause/resume/stop`. The callback should only enqueue quickly; call `check_error()` regularly to detect disconnected devices or overflow. `AudioFrame` contains PCM16, the `mic`/`remote` source, shared timestamps, and the actual sample rate/channel count. Windows preserves the device format; Linux returns 48 kHz mono. Pause and stop close the actual sources; resume preserves the session timeline.

Windows preserves WASAPI callback capture times through the queue. Linux estimates timestamps from PCM arriving through the pipe; alignment between the two sources has not been measured on physical Linux devices. Unexpected source changes, overflow, or backlog report an error and stop recording.

Windows/WASAPI has been tested with a playback test signal and microphone, including pause/stop. Clear speech from both sides of a real meeting and physical Linux/PulseAudio/PipeWire devices have not yet been verified.

Run tests: `python -m pytest -q` in `worker/`, and `npm test` in `bot/`.
