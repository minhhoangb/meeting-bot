# meeting-bot

Trợ lý ghi chú cuộc họp cá nhân, đang phát triển.

Phạm vi đã chốt:

- Windows và Linux.
- Ghi chú khi người dùng họp trên Teams, Google Meet, Zoom hoặc Discord.
- Bản đầu bắt đầu/dừng thủ công, lưu vào thư mục riêng trên máy.
- Cập nhật ghi chú liên tục, giữ ngữ cảnh và gom các ý cùng vấn đề.

Hiện có bot Discord, worker Python, phần lưu phiên cá nhân và thu riêng mic/âm thanh đầu ra trên Windows/Linux. Thu âm chưa nối với nhận dạng và cập nhật ghi chú live.

Phần lưu phiên dùng Python API, chạy từ thư mục `worker/`:

```python
from pathlib import Path
from worker.personal.models import TranscriptEvent
from worker.personal.store import LocalStore

store = LocalStore.create(Path.home() / "Meetings", "2026-11-29-hop-api", {"title": "Họp API"})
saved = store.append(TranscriptEvent(None, "cau-1", 1, "mic", 0, 2000, "Kiểm tra API", "final"))
store.save_notes("# Ghi chú\n\n- Kiểm tra API\n", {"topics": [], "applied_seq": saved.seq, "final": False})
```

Thay đường dẫn `Meetings` để chọn nơi lưu. Mỗi phiên mới tạo riêng `transcript.jsonl`, `notes.md`, `session.json`; tên phiên đã tồn tại sẽ bị từ chối. Gọi `save_notes` để cập nhật cùng tài liệu. Mở lại bằng `LocalStore(store.session_dir)` và gọi `replay()` để lấy bản sửa mới nhất của từng câu. Dùng một instance ghi cho mỗi phiên.

Lỗi ghi được trả về cho bên gọi; bản đã lưu được giữ lại. Nếu khôi phục `notes.md` cũng bị khóa, lỗi chỉ rõ đường dẫn bản sao phục hồi được giữ trên đĩa. Sau khi tiến trình bị ngắt, dựng lại ghi chú từ journal vì notes và checkpoint có thể chưa cùng lượt cập nhật.

Kiểm tra thu âm, chạy trong `worker/`:

```sh
python -m pip install -r requirements-personal.txt
python -m worker.personal.capture_check --list-devices
python -m worker.personal.capture_check --loopback "wasapi:13" --mic "wasapi:12" --seconds 5 --output ../data/audio-check-1
```

Thay ID bằng kết quả liệt kê trên máy; Linux dùng `pulse:<source-name>` cho mic và monitor, cần `pactl`/`parec` cùng PulseAudio hoặc PipeWire + `pipewire-pulse`. Thư mục đầu ra phải mới. Dùng tai nghe, nói và phát âm thanh họp khi thu thử; nghe riêng `mic.wav` và `remote.wav`. Loopback lấy **mọi âm thanh** trên đầu ra đã chọn; chưa khử vọng khi dùng loa ngoài. WAV là bản chẩn đoán được giữ lại, xóa sau khi nghe nếu không cần.

API chung: `AudioCapture(loopback_id, mic_id, on_frame)` trong `worker.personal.capture`, có `start/pause/resume/stop`. Callback chỉ enqueue nhanh; gọi `check_error()` thường xuyên để phát hiện mất thiết bị/overflow. `AudioFrame` chứa PCM16, nguồn `mic`/`remote`, mốc thời gian chung và sample rate/số kênh thực tế. Windows giữ định dạng thiết bị; Linux trả 48 kHz mono. Pause/stop đóng nguồn thật, resume giữ mốc thời gian phiên.

Windows giữ thời điểm thu từ callback WASAPI qua hàng đợi. Linux ước lượng thời điểm từ PCM đến qua pipe; chưa đo độ lệch hai nguồn trên thiết bị Linux thật. Đổi nguồn ngoài lựa chọn, overflow hoặc backlog đều báo lỗi và dừng thu.

Đã thử Windows/WASAPI với tín hiệu phát thử và micro, kiểm tra pause/stop; chưa xác nhận nghe rõ lời hai phía trong cuộc họp thật hoặc thử thiết bị Linux/PulseAudio/PipeWire thật.

Chạy test: `python -m pytest -q` trong `worker/`, `npm test` trong `bot/`.
