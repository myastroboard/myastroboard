"""
On-demand translation helper for dynamic third-party content.

Uses free, no-key external providers and keeps a small in-memory cache to
avoid repeated calls for identical text.

The request waits for the provider, so its time is limited: few calls for a text, a total time,
and few texts at once.
"""

from __future__ import annotations

import html
import re
import threading
import time
from typing import Any

from utils import outbound
from utils.logging_config import get_logger
from utils.lru_cache import LruCache

logger = get_logger(__name__)

_CACHE_TTL_SECONDS = 24 * 60 * 60
_CACHE_MAX_ENTRIES = 2000
# (source, target, text) -> (translated text, time, provider)
_TRANSLATION_CACHE = LruCache(_CACHE_MAX_ENTRIES)
_MAX_TEXT_LENGTH = 5000
_MYMEMORY_MAX_QUERY_CHARS = 450
_MYMEMORY_TIMEOUT_SECONDS = 8
_MYMEMORY_MAX_BYTES = 256 * 1024
# A translation is about as long as its text; one that is far longer is something else
_LENGTH_FACTOR = 4
_LENGTH_MARGIN = 200
# No further call for a text after that time
_TOTAL_SECONDS = 20.0
# Texts being translated at once, and how long another one waits for its turn
_SLOTS = threading.BoundedSemaphore(2)
_SLOT_WAIT_SECONDS = 2.0


def _cache_get(key: tuple[str, str, str]) -> tuple[str, str] | None:
    cached = _TRANSLATION_CACHE.get(key)
    if not cached:
        return None
    translated_text, created_at, provider = cached
    if (time.time() - created_at) > _CACHE_TTL_SECONDS:
        return None
    return translated_text, provider


def _cache_set(key: tuple[str, str, str], translated_text: str, provider: str) -> None:
    _TRANSLATION_CACHE.put(key, (translated_text, time.time(), provider))


def _translate_with_mymemory(text: str, source_lang: str, target_lang: str) -> str | None:
    """Translate text using MyMemory free endpoint (no API key required)."""
    url = "https://api.mymemory.translated.net/get"
    params = {
        "q": text,
        "langpair": f"{source_lang}|{target_lang}",
    }
    try:
        response = outbound.get(
            url,
            params=params,
            timeout=_MYMEMORY_TIMEOUT_SECONDS,
            seconds=_MYMEMORY_TIMEOUT_SECONDS,
            max_bytes=_MYMEMORY_MAX_BYTES,
        )
        if not response.ok:
            return None
        payload = response.json()
        translated = payload.get("responseData", {}).get("translatedText")
        if not isinstance(translated, str):
            return None
        translated = html.unescape(translated).strip()
        if not translated or len(translated) > _LENGTH_FACTOR * len(text) + _LENGTH_MARGIN:
            return None
        return translated
    except Exception as exc:
        logger.debug(f"MyMemory translation request failed: {exc}")
        return None


def _split_long_segment(segment: str, max_len: int) -> list[str]:
    """Split a long segment by sentence-like boundaries, then by whitespace if needed."""
    if len(segment) <= max_len:
        return [segment]

    pieces: list[str] = []
    # Keep sentence punctuation attached to each sentence.
    sentence_parts = re.split(r"(?<=[.!?])\s+", segment)
    current = ""

    for part in sentence_parts:
        if not part:
            continue
        candidate = part if not current else f"{current} {part}"
        if len(candidate) <= max_len:
            current = candidate
            continue

        if current:
            pieces.append(current)
            current = ""

        if len(part) <= max_len:
            current = part
            continue

        # Last resort: split a very long sentence by whitespace.
        words = part.split()
        line = ""
        for word in words:
            candidate_word_line = word if not line else f"{line} {word}"
            if len(candidate_word_line) <= max_len:
                line = candidate_word_line
            else:
                if line:
                    pieces.append(line)
                # If one token is still too long, hard-wrap it.
                if len(word) > max_len:
                    for i in range(0, len(word), max_len):
                        pieces.append(word[i : i + max_len])
                    line = ""
                else:
                    line = word
        if line:
            current = line

    if current:
        pieces.append(current)

    return pieces


def _chunk_text_for_provider(text: str, max_len: int) -> list[str]:
    """
    Build provider-safe chunks preserving paragraph boundaries where possible.

    Consecutive short lines share a chunk (the provider keeps their line breaks), so the number of
    chunks depends on the length of the text, not on its number of lines.
    """
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    lines: str | None = None  # the short lines (blank ones included) of the chunk being built

    for paragraph in text.split("\n"):
        joined = paragraph if lines is None else f"{lines}\n{paragraph}"
        if len(joined) <= max_len:
            lines = joined
            continue
        if lines is not None:
            chunks.append(lines)
        if len(paragraph) <= max_len:
            lines = paragraph
        else:
            chunks.extend(_split_long_segment(paragraph, max_len))
            lines = None

    if lines is not None:
        chunks.append(lines)
    return chunks


def _translate_with_mymemory_chunked(text: str, source_lang: str, target_lang: str) -> str | None:
    """
    Translate text with transparent chunking to stay within provider query limits.
    """
    chunks = _chunk_text_for_provider(text, _MYMEMORY_MAX_QUERY_CHARS)
    translated_chunks: list[str] = []
    deadline = time.monotonic() + _TOTAL_SECONDS

    for chunk in chunks:
        content = chunk.strip()
        if not content:
            translated_chunks.append(chunk)
            continue
        if time.monotonic() > deadline:
            logger.debug("Translation given up: the provider is too slow")
            return None
        translated_chunk = _translate_with_mymemory(content, source_lang, target_lang)
        if not translated_chunk:
            return None
        # The blank lines around the content stay where they are
        translated_chunks.append(chunk.replace(content, translated_chunk, 1))

    # Rebuild text and keep paragraph breaks.
    return "\n".join(translated_chunks)


def translate_text_on_demand(text: str, source_lang: str, target_lang: str) -> dict[str, Any]:
    """
    Translate dynamic text for UI on-demand.

    Returns a consistent payload even when the external service is unavailable.
    """
    source = (source_lang or "en").split("-")[0].lower().strip()
    target = (target_lang or "en").split("-")[0].lower().strip()
    original_text = (text or "").strip()

    if not original_text:
        return {
            "success": False,
            "translated_text": "",
            "source_lang": source,
            "target_lang": target,
            "cached": False,
            "provider": "none",
            "error": "missing_text",
        }

    if len(original_text) > _MAX_TEXT_LENGTH:
        return {
            "success": False,
            "translated_text": original_text,
            "source_lang": source,
            "target_lang": target,
            "cached": False,
            "provider": "none",
            "error": "text_too_long",
        }

    if source == target:
        return {
            "success": True,
            "translated_text": original_text,
            "source_lang": source,
            "target_lang": target,
            "cached": False,
            "provider": "none",
            "error": None,
        }

    cache_key = (source, target, original_text)
    cached = _cache_get(cache_key)
    if cached is not None:
        translated_text, provider = cached
        return {
            "success": True,
            "translated_text": translated_text,
            "source_lang": source,
            "target_lang": target,
            "cached": True,
            "provider": provider,
            "error": None,
        }

    translated = None
    if _SLOTS.acquire(timeout=_SLOT_WAIT_SECONDS):
        try:
            translated = _translate_with_mymemory_chunked(original_text, source, target)
        finally:
            _SLOTS.release()
    if translated:
        _cache_set(cache_key, translated, "mymemory")
        return {
            "success": True,
            "translated_text": translated,
            "source_lang": source,
            "target_lang": target,
            "cached": False,
            "provider": "mymemory",
            "error": None,
        }

    # Graceful fallback: keep original content visible and let frontend show
    # an unobtrusive "translation unavailable" hint.
    return {
        "success": False,
        "translated_text": original_text,
        "source_lang": source,
        "target_lang": target,
        "cached": False,
        "provider": "none",
        "error": "provider_unavailable",
    }
