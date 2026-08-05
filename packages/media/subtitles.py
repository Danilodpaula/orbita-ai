from __future__ import annotations

import re

from packages.media.schemas import TimedWord

MAX_WORDS_PER_CAPTION = 5
MAX_CAPTION_SECONDS = 1.8


def _timestamp(seconds: float) -> str:
    milliseconds = round(seconds * 1000)
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1_000)
    return f"{hours:02}:{minutes:02}:{whole_seconds:02},{milliseconds:03}"


def caption_chunks(script: str) -> list[str]:
    words = re.findall(r"\S+", script.strip())
    if not words:
        raise ValueError("script cannot be empty")
    return [
        " ".join(words[index : index + MAX_WORDS_PER_CAPTION])
        for index in range(0, len(words), MAX_WORDS_PER_CAPTION)
    ]


def build_srt(script: str, duration_seconds: float) -> str:
    chunks = caption_chunks(script)
    weights = [max(1, len(re.findall(r"\w+", chunk))) for chunk in chunks]
    total_weight = sum(weights)
    cursor = 0.0
    blocks: list[str] = []
    for index, (chunk, weight) in enumerate(zip(chunks, weights, strict=True), start=1):
        end = (
            duration_seconds
            if index == len(chunks)
            else cursor + duration_seconds * weight / total_weight
        )
        blocks.append(f"{index}\n{_timestamp(cursor)} --> {_timestamp(end)}\n{chunk}\n")
        cursor = end
    return "\n".join(blocks)


def build_aligned_srt(words: tuple[TimedWord, ...], *, time_scale: float = 1.0) -> str:
    if not words:
        raise ValueError("aligned words cannot be empty")
    if time_scale <= 0:
        raise ValueError("caption time scale must be positive")
    groups: list[list[TimedWord]] = []
    current: list[TimedWord] = []
    for word in words:
        current.append(word)
        elapsed = word.end_seconds - current[0].start_seconds
        sentence_end = bool(re.search(r"[.!?…]$", word.text))
        if len(current) >= MAX_WORDS_PER_CAPTION or elapsed >= MAX_CAPTION_SECONDS or sentence_end:
            groups.append(current)
            current = []
    if current:
        groups.append(current)

    blocks: list[str] = []
    for index, group in enumerate(groups, start=1):
        start = max((group[0].start_seconds - 0.04) * time_scale, 0.0)
        end = max((group[-1].end_seconds + 0.08) * time_scale, start + 0.25)
        text = " ".join(word.text.strip() for word in group).strip()
        blocks.append(f"{index}\n{_timestamp(start)} --> {_timestamp(end)}\n{text}\n")
    return "\n".join(blocks)
