"""
AI knowledge sync and answer helpers for the Telegram bot.
"""

from __future__ import annotations

import html
import logging
import math
import re
from collections import Counter
from pathlib import Path
from typing import Iterable

import requests
from bs4 import BeautifulSoup

import database as db
from config import AI_SOURCE_URLS, OPENAI_API_KEY, OPENAI_MODEL

try:
    from openai import OpenAI
except Exception:  # pragma: no cover
    OpenAI = None

try:
    from pypdf import PdfReader
except Exception:  # pragma: no cover
    PdfReader = None


REQUEST_TIMEOUT = 30
MIN_TERM_LEN = 3
MAX_CONTEXT_CHUNKS = 6
LOCAL_SOURCES_DIR = Path(__file__).resolve().parent / "ai_knowledge_sources"
ANTI_BOT_MARKERS = (
    "Please turn JavaScript on and reload the page.",
    "vddosw3data.js",
)
logger = logging.getLogger(__name__)


def _clean_text(text: str) -> str:
    text = html.unescape(text)
    text = re.sub(r"\r", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def _extract_post_text(page_html: str) -> tuple[str, str]:
    soup = BeautifulSoup(page_html, "html.parser")

    title = ""
    title_tag = soup.find("h1")
    if title_tag:
        title = _clean_text(title_tag.get_text(" ", strip=True))

    candidate_selectors = [
        ".message-body",
        ".bbWrapper",
        "article .message-content",
        "article .message-body",
    ]
    for selector in candidate_selectors:
        node = soup.select_one(selector)
        if node:
            text = _clean_text(node.get_text("\n", strip=True))
            if text:
                return title, text

    body = _clean_text(soup.get_text("\n", strip=True))
    return title, body


def _contains_anti_bot_page(text: str) -> bool:
    lowered = text.lower()
    return any(marker.lower() in lowered for marker in ANTI_BOT_MARKERS)


def _extract_local_file_text(path: Path) -> tuple[str, str]:
    if path.suffix.lower() == ".pdf":
        header = path.read_bytes()[:512]
        lowered_header = header.lower()
        if lowered_header.startswith(b"<!doctype") or lowered_header.startswith(b"<html"):
            raw = path.read_text(encoding="utf-8", errors="ignore")
            title, text = _extract_post_text(raw)
            return title or path.stem, text
        if PdfReader is None:
            raise RuntimeError("pypdf is not installed")
        reader = PdfReader(str(path))
        pages = []
        for page in reader.pages:
            page_text = page.extract_text() or ""
            if page_text.strip():
                pages.append(page_text)
        return path.stem, _clean_text("\n\n".join(pages))

    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".html", ".htm"}:
        title, text = _extract_post_text(raw)
        return title or path.stem, text
    return path.stem, _clean_text(raw)


def _split_chunks(source_text: str, max_chars: int = 1400) -> list[dict]:
    lines = [line.strip() for line in source_text.splitlines() if line.strip()]
    chunks: list[dict] = []
    current: list[str] = []
    current_heading = ""
    current_len = 0

    def flush() -> None:
        nonlocal current, current_heading, current_len
        if not current:
            return
        chunks.append(
            {
                "chunk_index": len(chunks),
                "heading": current_heading,
                "content": "\n".join(current).strip(),
            }
        )
        current = []
        current_heading = ""
        current_len = 0

    for line in lines:
        normalized = line.lower()
        is_heading = normalized.startswith(("глава", "статья", "раздел", "федеральный", "конституция", "кодекс"))
        if is_heading and current:
            flush()
            current_heading = line

        projected = current_len + len(line) + 1
        if current and projected > max_chars:
            flush()
            if is_heading:
                current_heading = line

        current.append(line)
        current_len += len(line) + 1

    flush()
    return chunks


def sync_all_sources() -> dict:
    session = requests.Session()
    session.trust_env = False
    db.clear_ai_knowledge()
    synced = 0
    failed: list[str] = []

    if LOCAL_SOURCES_DIR.exists():
        for path in sorted(LOCAL_SOURCES_DIR.iterdir()):
            if not path.is_file() or path.suffix.lower() not in {".txt", ".md", ".html", ".htm", ".pdf"}:
                continue
            if path.name.lower().startswith("readme"):
                continue
            try:
                title, text = _extract_local_file_text(path)
                chunks = _split_chunks(text)
                if text and chunks and not _contains_anti_bot_page(text):
                    db.replace_ai_source(f"file://{path.name}", title or path.stem, text, chunks)
                    synced += 1
                else:
                    failed.append(path.name)
            except Exception:
                failed.append(path.name)

    for url in AI_SOURCE_URLS:
        try:
            response = session.get(
                url,
                timeout=REQUEST_TIMEOUT,
                headers={"User-Agent": "Mozilla/5.0 MiltonBot/1.0"},
            )
            response.raise_for_status()
            title, text = _extract_post_text(response.text)
            chunks = _split_chunks(text)
            if text and chunks and not _contains_anti_bot_page(text):
                db.replace_ai_source(url, title or url, text, chunks)
                synced += 1
            else:
                failed.append(url)
        except Exception:
            failed.append(url)
    return {"synced": synced, "failed": failed}


def _tokenize(text: str) -> list[str]:
    return [
        term
        for term in re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", text.lower())
        if len(term) >= MIN_TERM_LEN
    ]


def search_knowledge(question: str, limit: int = MAX_CONTEXT_CHUNKS) -> list[dict]:
    chunks = db.list_ai_chunks()
    if not chunks:
        return []

    query_terms = _tokenize(question)
    if not query_terms:
        return chunks[:limit]

    query_counter = Counter(query_terms)
    scored: list[tuple[float, dict]] = []
    for chunk in chunks:
        haystack = f"{chunk['source_title']} {chunk['heading']} {chunk['content']}".lower()
        score = 0.0
        for term, weight in query_counter.items():
            count = haystack.count(term)
            if count:
                score += count * (1 + math.log1p(weight))
        if score > 0:
            scored.append((score, chunk))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored[:limit]]


def _format_context(chunks: Iterable[dict]) -> str:
    parts = []
    for idx, chunk in enumerate(chunks, start=1):
        heading = f"\nЗаголовок: {chunk['heading']}" if chunk.get("heading") else ""
        parts.append(
            f"[Источник {idx}] {chunk['source_title']}{heading}\n{chunk['content']}"
        )
    return "\n\n".join(parts)


def _openai_answer(question: str, chunks: list[dict]) -> str | None:
    if not OPENAI_API_KEY or OpenAI is None:
        return None

    try:
        client = OpenAI(api_key=OPENAI_API_KEY)
        context = _format_context(chunks)
        completion = client.chat.completions.create(
            model=OPENAI_MODEL,
            temperature=0.2,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Ты юридический помощник по законодательству Amazing RP. "
                        "Отвечай только на основе переданного контекста. "
                        "Если в контексте нет ответа, честно скажи об этом. "
                        "Отвечай кратко, понятно и по делу. "
                        "После основного ответа укажи источники списком."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Вопрос:\n{question}\n\nКонтекст:\n{context}",
                },
            ],
        )
        return completion.choices[0].message.content
    except Exception as exc:
        logger.warning("OpenAI answer failed, using fallback excerpts: %s", exc)
        return None


def answer_question(question: str) -> dict:
    chunks = search_knowledge(question)
    if not chunks:
        return {
            "ok": False,
            "answer": (
                "Я пока не нашёл в базе знаний релевантных материалов. "
                "Сначала нужно загрузить законодательство через скрипт синхронизации."
            ),
            "sources": [],
        }

    generated = _openai_answer(question, chunks)
    if generated:
        return {
            "ok": True,
            "answer": generated,
            "sources": chunks,
        }

    bullets = []
    for chunk in chunks[:3]:
        preview = chunk["content"][:420].strip()
        if len(chunk["content"]) > 420:
            preview += "..."
        heading = f" — {chunk['heading']}" if chunk.get("heading") else ""
        bullets.append(f"• {chunk['source_title']}{heading}\n{preview}")

    return {
        "ok": True,
        "answer": (
            "Нашёл наиболее подходящие фрагменты по вашему вопросу:\n\n"
            + "\n\n".join(bullets)
            + "\n\nЕсли хотите более точный ответ, подключите OpenAI API ключ в config.py."
        ),
        "sources": chunks,
    }
