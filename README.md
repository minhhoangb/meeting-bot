# meeting-bot

Trợ lý ghi chú cuộc họp cá nhân, đang phát triển.

Phạm vi đã chốt:

- Windows và Linux.
- Ghi chú khi người dùng họp trên Teams, Google Meet, Zoom hoặc Discord.
- Bản đầu bắt đầu/dừng thủ công, lưu vào thư mục riêng trên máy.
- Cập nhật ghi chú liên tục, giữ ngữ cảnh và gom các ý cùng vấn đề.

Hiện có giao diện desktop tiếng Việt để thu riêng mic/âm thanh cuộc họp, nhận dạng tăng dần, lưu transcript và cập nhật ghi chú theo chủ đề. Bot Discord hoạt động riêng.

## Giao diện ứng dụng cá nhân

Trên Windows, mở **`Start-MeetingBot.cmd`** tại thư mục dự án. Cần Python >=3.11 có Tkinter và PyAudioWPatch. Nếu chưa cài môi trường, chạy từ thư mục dự án:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r worker/requirements-personal.txt
.\Start-MeetingBot.cmd
```

Trên Linux desktop, cần Tkinter (thường là gói `python3-tk`), `pactl`/`parec` và phiên PulseAudio hoặc PipeWire + `pipewire-pulse` đang chạy. Từ `worker/`, chạy bằng Python của môi trường đã cài dependency:

```sh
python -m worker.personal.desktop
```

1. Nhập tên cuộc họp, chọn đầu ra đang phát tiếng họp và microphone nếu muốn thu giọng của bạn. Microphone mặc định tắt; ứng dụng không tự thu lúc mở.
2. Chọn thư mục lưu rồi bấm **Bắt đầu thu âm**. Các thanh tín hiệu giúp phát hiện nguồn chưa có tiếng; có tín hiệu không đảm bảo lời nói rõ.
3. Xem **Lời thoại trực tiếp**: câu tạm được sửa tại chỗ, phân biệt nguồn **Microphone / Âm thanh cuộc họp**, không suy đoán danh tính người nói. UI hiện tối đa 200 câu gần nhất.
4. Xem **Ghi chú theo chủ đề** và trạng thái xử lý. Dùng **Tạm dừng / Tiếp tục**; bấm **Kết thúc** để ngừng thu, chốt transcript rồi cập nhật ghi chú cuối. Chờ hoàn tất rồi bấm **Mở thư mục** để kiểm tra.

Phím tắt: **Alt+B** bắt đầu, **Alt+T** tạm dừng/tiếp tục, **Alt+K** kết thúc, **Alt+L** làm mới thiết bị.

Mỗi phiên tạo thư mục mới chứa `transcript.jsonl`, `notes.md`, `session.json` và `remote.wav`/`mic.wav` cho các nguồn đã nhận audio. Journal lưu ID/revision; đọc lại lấy bản sửa mới nhất (ví dụ API bên dưới). Ghi chú cập nhật cùng `notes.md`, lưu ID chủ đề, nguồn câu/revision và checkpoint trong `session.json`. Trạng thái thu nằm trong `metadata.status` và `recording`.

Để tạo ghi chú, cấu hình đủ `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` trong `.env` theo API tương thích OpenAI hiện có. **Transcript được gửi đến dịch vụ LLM đã chọn, kể cả nội dung tạm làm ngữ cảnh; dịch vụ bên ngoài nhận nội dung này. Lưu file local không có nghĩa AI chạy offline.** Thiếu cấu hình vẫn thu âm/lưu transcript bình thường, UI ghi rõ chưa tạo ghi chú.

AI chọn và gom **nguyên văn câu ổn định** theo chủ đề, giữ ID khi quay lại vấn đề và xét lại bản sửa transcript. Câu tạm chỉ làm ngữ cảnh; không tự sinh kết luận, người phụ trách hoặc hạn chót. Mỗi ý có nguồn `utterance_id@revision`; tiêu đề rút ngắn không đủ ngữ cảnh được thay bằng ID chủ đề. Đây là ghi chú trích lời có chọn lọc, chưa phải văn bản diễn giải tự do. Một worker LLM xử lý tuần tự; nội dung mới được gom cho lượt sau. Lỗi model/JSON/nguồn/lưu giữ ghi chú và checkpoint tốt gần nhất; UI báo lỗi hoặc mốc chưa xử lý hết, transcript tiếp tục lưu. Khi dừng, thử chốt lại theo transcript mới nhất rồi đóng kết nối LLM.

**WAV được giữ trên máy**, có thể xóa thủ công khi không cần. WAV nối tiếp PCM khi resume, không chèn im lặng; journal giữ mốc thời gian phiên, gồm khoảng pause. Lỗi thu/ASR/lưu transcript giữ dữ liệu đã ghi và hiển thị đường dẫn; không báo hoàn tất. Lỗi ghi chú hiển thị riêng, không dừng thu. Đóng cửa sổ đợi dừng thu, chốt transcript và ghi chú.

Whisper chạy local (CPU/int8, tiếng Việt), dùng `WHISPER_MODEL` trong `.env`, mặc định `small`. Cần cài đủ `requirements-personal.txt`; lần đầu có thể tải trọng số model. Nhận dạng dùng cửa sổ tối đa 30 giây, chạy khi thêm khoảng 2 giây audio, giữ đuôi chồng lấn 3 giây. ID/revision và đối chiếu từ/mốc thời gian ngăn nối lặp cửa sổ; đây là heuristic cần đánh giá với lời nói thật. UI báo số giây chờ; vượt hàng đợi 120 giây tổng hai nguồn sẽ dừng có lỗi, giữ WAV để không che giấu transcript thiếu. WAV tạm ASR được dọn sau mỗi lượt.

Requirements ghim PyAV 18.1.1 để tương thích faster-whisper 1.2.1; PyAV 19 làm lỗi đọc WAV. Môi trường đã cài trước đó cần chạy lại lệnh cài requirements ở trên.

Đo thử ngày 03/12/2026 với model `small`, CPU/int8, WAV tiếng Anh tổng hợp 14,09 giây: xử lý một file mất 3,23 giây, nhưng đường ASR tăng dần theo bước 2 giây mất 19,28 giây (RTF 1,37). **Chưa theo kịp realtime trong phép thử tăng dần này.** WER 0 trên mẫu ngắn này không chứng minh độ chính xác tiếng Việt/họp thật; chưa đo độ trễ đầu cuối hay hai nguồn đồng thời.

Loopback thu **mọi âm thanh** trên đầu ra đã chọn, kể cả ứng dụng khác. Dùng tai nghe để giảm vọng. Luồng ASR/ghi chú đã kiểm thử bằng thành phần giả; chất lượng LLM thật và thiết bị Linux thật vẫn cần kiểm chứng riêng. Inference native đang chạy chưa có timeout/hủy cưỡng bức: thiết bị được đóng trước, giao diện vẫn phản hồi và chờ ASR khi kết thúc. LLM dùng timeout HTTP hiện có (120 giây mỗi thao tác mạng); stop chờ lượt đang chạy và lượt cuối. Mỗi lượt gửi toàn bộ transcript mới nhất cùng danh mục chủ đề; phiên dài có thể vượt context của nhà cung cấp và báo lỗi giữ bản tốt. Nếu tiến trình bị kill, phần chưa nhận dạng có thể chỉ còn trong WAV; chưa có retry/rebuild audio tự động.

## API lưu phiên và kiểm tra thu âm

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
