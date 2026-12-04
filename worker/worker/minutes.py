"""Turn a transcript into meeting minutes with an LLM (any OpenAI-compatible API)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol

import httpx

VIETNAM_TZ = timezone(timedelta(hours=7))

SYSTEM_PROMPT = """Bạn là thư ký cuộc họp. Từ bản ghi lời nói dưới đây, viết biên bản bằng tiếng Việt, định dạng Markdown, gồm các mục:
## Nội dung chính
## Quyết định
## Việc cần làm
(mỗi dòng: việc – người phụ trách – hạn chót; ghi "chưa rõ" nếu không ai nói)
## Vấn đề còn mở

Quy tắc: chỉ dùng thông tin có trong bản ghi, không suy đoán hay bịa thêm. Mục nào không có nội dung thì ghi "Không có".
Bản ghi do máy nhận dạng giọng nói nên có thể sai chính tả hoặc sai từ chuyên môn; sửa khi chắc chắn, giữ nguyên khi không chắc."""


class Summarizer(Protocol):
    def summarize(self, transcript: str, participants: list[str]) -> str: ...


class OpenAICompatibleSummarizer:
    def __init__(self, base_url: str, api_key: str, model: str, client: httpx.Client | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.client = client or httpx.Client(timeout=120)

    def summarize(self, transcript: str, participants: list[str]) -> str:
        user_message = f"Người tham dự: {', '.join(participants)}\n\nBản ghi:\n{transcript}"
        return self.complete(SYSTEM_PROMPT, user_message)

    def complete(self, system_prompt: str, user_message: str) -> str:
        response = self.client.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "temperature": 0.2,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
            },
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"].strip()

    def close(self) -> None:
        self.client.close()


def render_minutes(started_at: str, participants: list[str], body: str) -> str:
    started = datetime.fromisoformat(started_at.replace("Z", "+00:00")).astimezone(VIETNAM_TZ)
    header = f"# Biên bản họp – {started:%d/%m/%Y %H:%M}\n**Thành phần tham dự:** {', '.join(participants) or 'không rõ'}"
    return f"{header}\n\n{body}"


def fallback_body(transcript: str) -> str:
    return f"_Chưa cấu hình LLM nên chưa có tóm tắt; dưới đây là bản ghi lời nói._\n\n{transcript}"
