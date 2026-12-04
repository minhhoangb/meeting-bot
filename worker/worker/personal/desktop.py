"""Vietnamese desktop recording controls. Run: python -m worker.personal.desktop."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import tkinter as tk
from datetime import datetime
from pathlib import Path
from threading import Thread
from tkinter import filedialog, ttk
from uuid import uuid4

from worker.personal.capture import list_devices
from worker.personal.recording import RecordingSession


BG = "#F2F5F4"
PAPER = "#FFFFFF"
TEXT = "#172D2A"
MUTED = "#526561"
ACCENT = "#166B57"
ERROR = "#A12E28"


class MeetingApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.state = "idle"
        self.busy = False
        self.closing = False
        self.session = None
        self.saved_directory = None
        self.output_choices = {}
        self.mic_choices = {"Không thu microphone": None}
        self._results = queue.Queue()
        self._destroyed = False
        self._transcript_version = -1
        self._notes_markdown = None
        self.notes_processing = tk.StringVar(value="Chưa bắt đầu tạo ghi chú.")
        self.processing = tk.StringVar(value="Chưa nhận dạng. Mô hình chạy trên máy; lần đầu có thể cần tải trọng số.")
        self.title = tk.StringVar(value="Cuộc họp " + datetime.now().strftime("%d/%m/%Y"))
        self.folder = tk.StringVar(value=str(Path.home() / "Meetings"))
        self.loopback = tk.StringVar()
        self.microphone = tk.StringVar(value="Không thu microphone")
        self.message = tk.StringVar(value="Chọn nguồn âm thanh trước khi bắt đầu. Microphone đang tắt.")
        self.status = tk.StringVar(value="Chưa bắt đầu")
        self.clock = tk.StringVar(value="00:00:00")
        self.location = tk.StringVar(value="Mỗi cuộc họp được lưu trong một thư mục riêng.")
        self.root.title("Meeting Bot · Thu âm cá nhân")
        width = min(1000, self.root.winfo_screenwidth() - 80)
        height = min(800, self.root.winfo_screenheight() - 120)
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(780, 480)
        self.root.configure(background=BG)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self.root.bind("<Alt-b>", lambda event: self.start())
        self.root.bind("<Alt-t>", lambda event: self.toggle_pause())
        self.root.bind("<Alt-k>", lambda event: self.stop())
        self.root.bind("<Alt-l>", lambda event: self.refresh_devices())
        self.root.bind("<Configure>", self._resize)
        self.root.bind("<FocusIn>", self._reveal_focus)
        for widget in (self.root, self.output_combo, self.mic_combo):
            widget.bind("<MouseWheel>", lambda event: self._scroll(-int(event.delta / 120)))
            widget.bind("<Button-4>", lambda event: self._scroll(-1))
            widget.bind("<Button-5>", lambda event: self._scroll(1))
        self.root.bind("<Next>", lambda event: self.canvas.yview_scroll(1, "pages"))
        self.root.bind("<Prior>", lambda event: self.canvas.yview_scroll(-1, "pages"))
        self.title_entry.focus_set()
        self.refresh_devices()
        self._poll_id = self.root.after(80, self._poll)

    def _build(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        font = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"
        style.configure(".", font=(font, 10), foreground=TEXT, background=BG)
        style.configure("Card.TFrame", background=PAPER)
        style.configure("TLabel", background=BG)
        style.configure("Card.TLabel", background=PAPER)
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("CardMuted.TLabel", foreground=MUTED, background=PAPER)
        style.configure("Heading.TLabel", font=(font, 24, "bold"))
        style.configure("Section.TLabel", background=PAPER, font=(font, 12, "bold"))
        style.configure("Clock.TLabel", background=PAPER, font=(font, 34, "bold"))
        style.configure("TButton", padding=(12, 11), background="#E5ECE9", borderwidth=1)
        style.map("TButton", background=[("disabled", "#EDF0EE"), ("active", "#D7E3DE")],
                  foreground=[("disabled", "#64716D")])
        style.configure("Primary.TButton", background=ACCENT, foreground=PAPER, font=(font, 11, "bold"))
        style.map("Primary.TButton", background=[("disabled", "#E5ECE9"), ("active", "#10503F")],
                  foreground=[("disabled", "#64716D"), ("!disabled", PAPER)])
        style.configure("TEntry", padding=9, fieldbackground=PAPER)
        style.configure("TCombobox", padding=8, fieldbackground=PAPER)
        style.map("TEntry", bordercolor=[("focus", ACCENT)])
        style.map("TCombobox", bordercolor=[("focus", ACCENT)])
        style.configure("Level.Horizontal.TProgressbar", background=ACCENT,
                        troughcolor="#E5ECE9", borderwidth=0, thickness=7)

        scrollbar = ttk.Scrollbar(self.root, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        self.canvas = tk.Canvas(self.root, background=BG, highlightthickness=0,
                                yscrollcommand=scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=self.canvas.yview)
        shell = self.shell = ttk.Frame(self.canvas, padding=(26, 22))
        self._content = self.canvas.create_window((0, 0), window=shell, anchor="nw")
        self.canvas.bind("<Configure>", lambda event: self.canvas.itemconfigure(self._content, width=event.width))
        shell.bind("<Configure>", lambda event: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        ttk.Label(shell, text="MEETING BOT", foreground=ACCENT, font=(font, 10, "bold")).pack(anchor="w")
        ttk.Label(shell, text="Không bỏ lỡ cuộc trò chuyện.", style="Heading.TLabel").pack(anchor="w", pady=(6, 4))
        ttk.Label(shell, text="Chọn nguồn âm thanh, bắt đầu thu và lưu bản ghi riêng trên máy.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 20))

        body = ttk.Frame(shell)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3, uniform="body")
        body.columnconfigure(1, weight=2, uniform="body")
        body.rowconfigure(0, weight=1)
        setup = ttk.Frame(body, style="Card.TFrame", padding=20)
        setup.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        setup.columnconfigure(0, weight=1)
        ttk.Label(setup, text="01  Chuẩn bị cuộc họp", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 18))
        ttk.Label(setup, text="Tên cuộc họp", style="Card.TLabel").grid(row=1, column=0, sticky="w")
        self.title_entry = ttk.Entry(setup, textvariable=self.title)
        self.title_entry.grid(row=2, column=0, sticky="ew", pady=(6, 16))
        ttk.Label(setup, text="Âm thanh cuộc họp *", style="Card.TLabel").grid(row=3, column=0, sticky="w")
        self.output_combo = ttk.Combobox(setup, textvariable=self.loopback, state="readonly", width=20)
        self.output_combo.grid(row=4, column=0, sticky="ew", pady=(6, 6))
        self.output_hint = ttk.Label(setup, text="Chọn tai nghe hoặc loa đang phát tiếng cuộc họp.",
                                     style="CardMuted.TLabel", wraplength=380)
        self.output_hint.grid(row=5, column=0, sticky="w", pady=(0, 16))
        ttk.Label(setup, text="Microphone của bạn", style="Card.TLabel").grid(row=6, column=0, sticky="w")
        self.mic_combo = ttk.Combobox(setup, textvariable=self.microphone, state="readonly", width=20)
        self.mic_combo.grid(row=7, column=0, sticky="ew", pady=(6, 10))
        self.refresh_button = ttk.Button(setup, text="Làm mới thiết bị", command=self.refresh_devices, underline=0)
        self.refresh_button.grid(row=8, column=0, sticky="w", pady=(0, 18))
        ttk.Label(setup, text="Thư mục lưu bản ghi", style="Card.TLabel").grid(row=9, column=0, sticky="w")
        folder_row = ttk.Frame(setup, style="Card.TFrame")
        folder_row.grid(row=10, column=0, sticky="ew", pady=(6, 12))
        folder_row.columnconfigure(0, weight=1)
        self.folder_entry = ttk.Entry(folder_row, textvariable=self.folder, width=12)
        self.folder_entry.grid(row=0, column=0, sticky="ew")
        self.browse_button = ttk.Button(folder_row, text="Chọn…", command=self.choose_folder)
        self.browse_button.grid(row=0, column=1, padx=(6, 0))
        self.audio_notice = ttk.Label(setup, text="Lưu ý: thu mọi âm thanh trên đầu ra đã chọn. Dùng tai nghe để giảm vọng.",
                                      style="CardMuted.TLabel", wraplength=380)
        self.audio_notice.grid(row=11, column=0, sticky="w")
        self.ai_notice = ttk.Label(setup, text="AI: khi cấu hình LLM, lời thoại được gửi đến dịch vụ LLM đã chọn; "
            "dịch vụ bên ngoài nhận nội dung transcript. File lưu trên máy không có nghĩa AI chạy offline. "
            "Thiếu cấu hình: vẫn thu âm/lưu transcript, chưa tạo ghi chú.",
            style="CardMuted.TLabel", wraplength=380)
        self.ai_notice.grid(row=12, column=0, sticky="w", pady=(12, 0))

        panel = ttk.Frame(body, style="Card.TFrame", padding=20)
        panel.grid(row=0, column=1, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text="02  Điều khiển thu âm", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 18))
        self.status_label = ttk.Label(panel, textvariable=self.status, style="Card.TLabel", foreground=MUTED)
        self.status_label.grid(row=1, column=0, sticky="w")
        ttk.Label(panel, textvariable=self.clock, style="Clock.TLabel").grid(row=2, column=0, sticky="w", pady=(8, 2))
        ttk.Label(panel, text="Thời gian thu · không tính tạm dừng", style="CardMuted.TLabel",
                  wraplength=260).grid(row=3, column=0, sticky="w", pady=(0, 24))
        self.meters = {}
        for index, (source, label) in enumerate([("remote", "Âm thanh cuộc họp"), ("mic", "Microphone")]):
            ttk.Label(panel, text=label, style="Card.TLabel").grid(row=4 + index * 2, column=0, sticky="w", pady=(0, 7))
            meter = ttk.Progressbar(panel, style="Level.Horizontal.TProgressbar", maximum=1)
            meter.grid(row=5 + index * 2, column=0, sticky="ew", pady=(0, 16))
            self.meters[source] = meter
        self.signal = tk.StringVar(value="Chưa thu âm. Microphone đang tắt.")
        self.signal_label = ttk.Label(panel, textvariable=self.signal, style="CardMuted.TLabel", wraplength=260)
        self.signal_label.grid(row=8, column=0, sticky="w", pady=(0, 18))
        panel.rowconfigure(9, weight=1)
        self.start_button = ttk.Button(panel, text="Bắt đầu thu âm", style="Primary.TButton", command=self.start, underline=0)
        self.start_button.grid(row=10, column=0, sticky="ew", pady=(0, 8))
        actions = ttk.Frame(panel, style="Card.TFrame")
        actions.grid(row=11, column=0, sticky="ew")
        actions.columnconfigure((0, 1), weight=1, uniform="actions")
        self.pause_button = ttk.Button(actions, text="Tạm dừng", command=self.toggle_pause, underline=0)
        self.pause_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.stop_button = ttk.Button(actions, text="Kết thúc", command=self.stop, underline=0)
        self.stop_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))

        transcript_panel = ttk.Frame(shell, style="Card.TFrame", padding=20)
        transcript_panel.pack(fill="both", expand=True, pady=(14, 0))
        ttk.Label(transcript_panel, text="03  Lời thoại trực tiếp", style="Section.TLabel").pack(anchor="w")
        ttk.Label(transcript_panel, textvariable=self.processing, style="CardMuted.TLabel",
                  wraplength=700).pack(anchor="w", pady=(6, 8))
        transcript_row = ttk.Frame(transcript_panel, style="Card.TFrame")
        transcript_row.pack(fill="both", expand=True)
        self.transcript = tk.Text(transcript_row, height=7, wrap="word", font=(font, 10),
                                  background=PAPER, foreground=TEXT, relief="flat", padx=4, pady=4,
                                  state="disabled", takefocus=True)
        transcript_scroll = ttk.Scrollbar(transcript_row, command=self.transcript.yview)
        self.transcript.configure(yscrollcommand=transcript_scroll.set)
        transcript_scroll.pack(side="right", fill="y")
        self.transcript.pack(side="left", fill="both", expand=True)
        ttk.Label(transcript_panel, text="Hiện tối đa 200 câu gần nhất. Toàn bộ các lần sửa được lưu trong transcript.jsonl. "
                  "Microphone và âm thanh cuộc họp là nguồn thu, không xác định danh tính người nói.",
                  style="CardMuted.TLabel", wraplength=700).pack(anchor="w", pady=(8, 0))

        notes_panel = ttk.Frame(shell, style="Card.TFrame", padding=20)
        notes_panel.pack(fill="both", expand=True, pady=(14, 0))
        ttk.Label(notes_panel, text="04  Ghi chú theo chủ đề", style="Section.TLabel").pack(anchor="w")
        ttk.Label(notes_panel, textvariable=self.notes_processing, style="CardMuted.TLabel",
                  wraplength=700).pack(anchor="w", pady=(6, 8))
        notes_row = ttk.Frame(notes_panel, style="Card.TFrame")
        notes_row.pack(fill="both", expand=True)
        self.notes = tk.Text(notes_row, height=9, wrap="word", font=(font, 10),
                             background=PAPER, foreground=TEXT, relief="flat", padx=4, pady=4,
                             state="disabled", takefocus=True)
        notes_scroll = ttk.Scrollbar(notes_row, command=self.notes.yview)
        self.notes.configure(yscrollcommand=notes_scroll.set)
        notes_scroll.pack(side="right", fill="y")
        self.notes.pack(side="left", fill="both", expand=True)

        self.message_label = ttk.Label(shell, textvariable=self.message, wraplength=900, justify="left")
        self.message_label.pack(anchor="w", fill="x", pady=(18, 8))
        saved = ttk.Frame(shell)
        saved.pack(fill="x")
        saved.columnconfigure(0, weight=1)
        self.location_label = ttk.Label(saved, textvariable=self.location, style="Muted.TLabel", wraplength=700)
        self.location_label.grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.open_button = ttk.Button(saved, text="Mở thư mục", command=self.open_folder)
        self.open_button.grid(row=0, column=1, sticky="e")
        ttk.Separator(shell).pack(fill="x", pady=(14, 10))
        self.footer = ttk.Label(shell,
            text="WAV được giữ trên máy  ·  Ghi chú AI có nguồn transcript  ·  Alt+B: bắt đầu  /  Alt+T: tạm dừng  /  Alt+K: kết thúc",
            style="Muted.TLabel", wraplength=900)
        self.footer.pack(anchor="w")
        self._controls()

    def _resize(self, event):
        if event.widget is not self.root:
            return
        width = max(250, event.width - 58)
        self.message_label.configure(wraplength=width)
        self.footer.configure(wraplength=width)
        self.location_label.configure(wraplength=max(200, width - 160))
        self.output_hint.configure(wraplength=max(180, int(width * 0.6) - 65))
        self.audio_notice.configure(wraplength=max(180, int(width * 0.6) - 65))
        self.ai_notice.configure(wraplength=max(180, int(width * 0.6) - 65))
        self.signal_label.configure(wraplength=max(150, int(width * 0.4) - 45))

    def _reveal_focus(self, event):
        if event.widget is self.root:
            return
        bounds = self.canvas.bbox("all")
        if bounds is None or bounds[3] <= self.canvas.winfo_height():
            return
        top = event.widget.winfo_rooty() - self.shell.winfo_rooty()
        bottom = top + event.widget.winfo_height()
        visible_top = self.canvas.canvasy(0)
        height = self.canvas.winfo_height()
        if top < visible_top:
            self.canvas.yview_moveto(max(0, top - 8) / bounds[3])
        elif bottom > visible_top + height:
            self.canvas.yview_moveto((bottom - height + 8) / bounds[3])

    def _scroll(self, units):
        bounds = self.canvas.bbox("all")
        if bounds is not None and bounds[3] > self.canvas.winfo_height():
            self.canvas.yview_scroll(units, "units")
        return "break"

    def _controls(self):
        editable = not self.busy and self.session is None and not self.closing
        for widget in [self.title_entry, self.folder_entry, self.browse_button, self.refresh_button]:
            widget.state(["!disabled"] if editable else ["disabled"])
        for widget in [self.output_combo, self.mic_combo]:
            widget.configure(state="readonly" if editable else "disabled")
        self.start_button.state(["!disabled"] if editable else ["disabled"])
        active = not self.busy and self.session is not None and not self.closing
        self.pause_button.state(["!disabled"] if active else ["disabled"])
        self.stop_button.state(["!disabled"] if active else ["disabled"])
        self.pause_button.configure(text="Tiếp tục" if self.state == "paused" else "Tạm dừng")
        self.open_button.state(["!disabled"] if self.saved_directory else ["disabled"])

    def _run(self, task, success, failure):
        self.busy = True
        self._controls()

        def work():
            try:
                value = task()
            except Exception as error:
                self._results.put((failure, error))
            else:
                self._results.put((success, value))

        Thread(target=work, name="desktop-operation", daemon=True).start()

    def refresh_devices(self):
        if self.busy or self.session is not None or self.closing:
            return
        self.message.set("Đang tìm thiết bị âm thanh…")
        self._run(list_devices, self._devices_ready, self._devices_failed)

    def _devices_ready(self, devices):
        old_output = self.output_choices.get(self.loopback.get())
        old_mic = self.mic_choices.get(self.microphone.get())
        # IDs disambiguate identical names without making people type device IDs.
        self.output_choices = {f"{d['label']} · {d['id']}": d["id"] for d in devices if d["kind"] == "loopback"}
        self.mic_choices = {"Không thu microphone": None}
        self.mic_choices.update({f"{d['label']} · {d['id']}": d["id"] for d in devices if d["kind"] == "mic"})
        self.output_combo.configure(values=list(self.output_choices))
        self.mic_combo.configure(values=list(self.mic_choices))
        self.loopback.set(next((label for label, device in self.output_choices.items() if device == old_output), ""))
        self.microphone.set(next((label for label, device in self.mic_choices.items() if device == old_mic), "Không thu microphone"))
        self.message_label.configure(foreground=TEXT)
        self.message.set("Chọn âm thanh cuộc họp và microphone nếu muốn thu giọng của bạn."
                         if self.output_choices else "Chưa tìm thấy đầu ra âm thanh. Kết nối tai nghe/loa rồi bấm Làm mới thiết bị.")

    def _devices_failed(self, error):
        self.output_choices = {}
        self.loopback.set("")
        self.output_combo.configure(values=[])
        hint = ("Kiểm tra PyAudioWPatch trong môi trường Python."
                if sys.platform == "win32" else "Kiểm tra pactl/parec và phiên PulseAudio hoặc PipeWire đang chạy.")
        self._show_error(f"Không đọc được thiết bị. {hint} Sau đó bấm Làm mới thiết bị.\nChi tiết: {error}")

    def choose_folder(self):
        selected = filedialog.askdirectory(parent=self.root, title="Chọn nơi lưu các cuộc họp")
        if selected:
            self.folder.set(selected)

    def _recording_task(self, task, success):
        session = self.session

        def work():
            try:
                return task()
            except Exception as error:
                try:
                    session.stop()
                except Exception as cleanup_error:
                    error.add_note(f"Đóng phiên: {cleanup_error}")
                raise

        self._run(work, success, lambda error: self._recording_failed(error, session))

    def start(self):
        if self.busy or self.session is not None or self.closing:
            return
        if not self.title.get().strip():
            self._show_error("Nhập tên cuộc họp trước khi bắt đầu.")
            self.title_entry.focus_set()
            return
        output = self.output_choices.get(self.loopback.get())
        if output is None:
            self._show_error("Chọn âm thanh cuộc họp đang phát trên tai nghe hoặc loa.")
            self.output_combo.focus_set()
            return
        if not self.folder.get().strip():
            self._show_error("Chọn thư mục lưu bản ghi trước khi bắt đầu.")
            self.folder_entry.focus_set()
            return
        directory = Path(self.folder.get()).expanduser() / (datetime.now().strftime("%Y-%m-%d_%H%M%S_") + uuid4().hex[:8])
        self.session = RecordingSession(directory, self.title.get().strip(), output,
                                        self.mic_choices.get(self.microphone.get()))
        self.saved_directory = None
        self.location.set(str(directory))
        self.clock.set("00:00:00")
        self._transcript_version = -1
        self._notes_markdown = None
        self._update_transcript(self.session)
        self._update_notes(self.session)
        self.state = "starting"
        self.status.set("Đang mở thiết bị…")
        self.message_label.configure(foreground=TEXT)
        self.message.set("Đang chuẩn bị bản ghi. Vui lòng chờ…")
        self._recording_task(self.session.start, lambda value: self._started())

    def _started(self):
        self.state = "recording"
        self.status.set("●  Đang thu âm")
        self.status_label.configure(foreground=ACCENT)
        self.message.set("Đang lưu WAV và nhận dạng trên máy. Lời thoại tạm có thể được sửa. "
                         "Xem trạng thái ghi chú bên dưới; bấm Kết thúc để chốt transcript và ghi chú.")
        self.stop_button.focus_set()

    def toggle_pause(self):
        if self.busy or self.session is None or self.closing:
            return
        paused = self.state == "paused"
        self.status.set("Đang tiếp tục…" if paused else "Đang tạm dừng…")
        self._recording_task(self.session.resume if paused else self.session.pause,
                             lambda value: self._paused_or_resumed(paused))

    def _paused_or_resumed(self, was_paused):
        self.state = "recording" if was_paused else "paused"
        self.status.set("●  Đang thu âm" if was_paused else "Ⅱ  Đã tạm dừng")
        self.status_label.configure(foreground=ACCENT if was_paused else MUTED)
        self.message.set("Đã tiếp tục thu âm." if was_paused else "Đã đóng các nguồn âm thanh. Bấm Tiếp tục để thu tiếp cùng bản ghi.")

    def stop(self):
        if self.busy or self.session is None:
            return
        self.state = "stopping"
        self.status.set("Đang lưu và đóng…")
        self.message.set("Đang đóng thiết bị, chốt transcript rồi cập nhật ghi chú cuối. LLM có thể cần thời gian; vui lòng chờ…")
        self._recording_task(self.session.stop, lambda value: self._stopped())

    def _stopped(self):
        session = self.session
        self._update_transcript(session)
        self._update_notes(session)
        self.processing.set("Đã lưu transcript cuối vào transcript.jsonl.")
        self.saved_directory = session.directory
        self.clock.set(self._format_time(session.elapsed))
        missing = ["âm thanh cuộc họp" if source == "remote" else "microphone" for source in session.missing_sources]
        self.session = None
        self.state = "completed"
        self.status.set("✓  Đã kết thúc")
        self.status_label.configure(foreground=ACCENT)
        self.signal.set("Đã dừng thu âm.")
        self.message.set("Đã đóng bản ghi nhưng chưa nhận được tín hiệu từ " + ", ".join(missing) +
                         ". Kiểm tra thiết bị/âm lượng trước phiên tiếp theo."
                         if missing else "Đã lưu WAV và transcript. " + self.notes_processing.get())
        self.open_button.focus_set()

    def _show_error(self, text):
        self.message_label.configure(foreground=ERROR)
        self.message.set(text)

    def _recording_failed(self, error, session):
        self._update_transcript(session)
        self._update_notes(session)
        self.processing.set("Phiên chưa hoàn tất. Transcript đã lưu và WAV, nếu có, được giữ lại.")
        self.session = None
        self.saved_directory = session.directory if session.directory.is_dir() else None
        self.state = "error"
        self.status.set("Cần kiểm tra")
        self.status_label.configure(foreground=ERROR)
        self.signal.set("Đã yêu cầu dừng thu âm.")
        notes = "\n".join(getattr(error, "__notes__", []))
        self._show_error(f"Không hoàn tất bản ghi/nhận dạng. Kiểm tra mô hình, thiết bị và quyền/dung lượng thư mục, rồi thử lại. "
                         f"Dữ liệu đã ghi, nếu có, được giữ tại:\n{session.directory}\nChi tiết: {error}" +
                         (f"\n{notes}" if notes else ""))
        # Keep an error visible instead of closing the window over it.
        self.closing = False

    def open_folder(self):
        if self.saved_directory is None:
            return
        try:
            if sys.platform == "win32":
                os.startfile(str(self.saved_directory))
            else:
                subprocess.Popen(["xdg-open", str(self.saved_directory)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            self._show_error(f"Không mở được thư mục. Bạn có thể sao chép đường dẫn ở trên. Chi tiết: {error}")

    @staticmethod
    def _format_time(seconds):
        seconds = int(seconds)
        return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"

    def _update_transcript(self, session):
        version, events = session.transcript_snapshot()
        backlog = session.backlog_seconds
        self.processing.set(
            f"Đang chờ xử lý: {backlog:.1f} giây âm thanh (tổng hai nguồn). "
            + ("Xử lý đang chậm; bản WAV vẫn được giữ." if backlog >= 10 else
               "Lần đầu có thể cần tải/nạp mô hình." if not events else "Đang nhận dạng trên máy."))
        if version == self._transcript_version:
            return
        self._transcript_version = version
        position = self.transcript.yview()
        follow = position[1] >= .98
        lines = []
        for event in events:
            if not event.text:
                continue
            source = "Microphone" if event.source == "mic" else "Âm thanh cuộc họp"
            state = "Tạm" if event.status == "partial" else "Đã chốt"
            lines.append(f"[{self._format_time(event.start_ms / 1000)}] {source} · {state}\n{event.text}\n")
        self.transcript.configure(state="normal")
        self.transcript.delete("1.0", "end")
        self.transcript.insert("1.0", "\n".join(lines) or "Chưa có lời thoại. Đang chờ âm thanh để nhận dạng.")
        self.transcript.configure(state="disabled")
        if follow:
            self.transcript.see("end")
        else:
            self.transcript.yview_moveto(position[0])

    def _update_notes(self, session):
        snapshot = session.notes_snapshot()
        self.notes_processing.set(snapshot["message"])
        if snapshot["markdown"] == self._notes_markdown:
            return
        self._notes_markdown = snapshot["markdown"]
        position = self.notes.yview()
        self.notes.configure(state="normal")
        self.notes.delete("1.0", "end")
        self.notes.insert("1.0", snapshot["markdown"])
        self.notes.configure(state="disabled")
        self.notes.yview_moveto(position[0])

    def _poll(self):
        if self._destroyed:
            return
        try:
            callback, value = self._results.get_nowait()
        except queue.Empty:
            pass
        else:
            self.busy = False
            callback(value)
            self._controls()
        if self.closing and not self.busy:
            if self.session is not None:
                self.stop()
            else:
                self._destroy()
                return
        if self.session is not None:
            self._update_transcript(self.session)
            self._update_notes(self.session)
        if self.session is not None and not self.busy:
            session = self.session
            self.clock.set(self._format_time(session.elapsed))
            levels = session.levels
            for source, meter in self.meters.items():
                meter["value"] = levels.get(source, 0)
            if self.state == "paused":
                self.signal.set("Nguồn âm thanh đang đóng.")
            else:
                sources = ["remote"] + (["mic"] if session.mic_id is not None else [])
                quiet = ["âm thanh cuộc họp" if source == "remote" else "microphone"
                         for source in sources if levels.get(source, 0) == 0]
                self.signal.set("Hiện chưa có tín hiệu: " + ", ".join(quiet) + ". Kiểm tra âm lượng nếu đang có người nói."
                                if quiet else "Đang nhận tín hiệu. Kiểm tra đúng nguồn bạn muốn thu.")
            try:
                session.check_error()
            except Exception as caught:
                self._recording_task(lambda error=caught: self._raise(error), lambda value: None)
        elif self.session is None:
            for meter in self.meters.values():
                meter["value"] = 0
        self._poll_id = self.root.after(80, self._poll)

    @staticmethod
    def _raise(error):
        raise error

    def close(self):
        if self._destroyed:
            return
        self.closing = True
        self._controls()
        if self.busy:
            self.message.set("Đang chờ thao tác hoàn tất để đóng bản ghi an toàn…")
        elif self.session is not None:
            self.stop()
        else:
            self._destroy()

    def _destroy(self):
        self._destroyed = True
        if hasattr(self, "_poll_id"):
            self.root.after_cancel(self._poll_id)
        self.root.destroy()


def main():
    try:
        root = tk.Tk()
    except tk.TclError as error:
        print(f"Không mở được giao diện desktop. Kiểm tra Tkinter và phiên desktop. Chi tiết: {error}", file=sys.stderr)
        return 1
    MeetingApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
