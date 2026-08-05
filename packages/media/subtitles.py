from __future__ import annotations

import re

MAX_WORDS_PER_CAPTION = 8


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
