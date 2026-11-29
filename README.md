# meeting-bot

Trợ lý ghi chú cuộc họp cá nhân, đang phát triển.

Phạm vi đã chốt:

- Windows và Linux.
- Ghi chú khi người dùng họp trên Teams, Google Meet, Zoom hoặc Discord.
- Bản đầu bắt đầu/dừng thủ công, lưu vào thư mục riêng trên máy.
- Cập nhật ghi chú liên tục, giữ ngữ cảnh và gom các ý cùng vấn đề.

Hiện có bot Discord, worker Python và phần lưu phiên cá nhân. Thu âm và cập nhật ghi chú tự động cho luồng cá nhân chưa được nối.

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

Chạy test: `python -m pytest -q` trong `worker/`, `npm test` trong `bot/`.
