from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from packages.media.schemas import ScenePlan, TimedWord

MIN_WORDS_PER_CAPTION = 2
MAX_WORDS_PER_CAPTION = 6
MAX_CAPTION_SECONDS = 2.4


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
    chunks = [
        words[index : index + MAX_WORDS_PER_CAPTION]
        for index in range(0, len(words), MAX_WORDS_PER_CAPTION)
    ]
    if len(chunks) > 1 and len(chunks[-1]) == 1:
        chunks[-1].insert(0, chunks[-2].pop())
    return [" ".join(chunk) for chunk in chunks]


def _timed_groups(sentence: list[TimedWord]) -> list[list[TimedWord]]:
    groups: list[list[TimedWord]] = []
    current: list[TimedWord] = []
    for word in sentence:
        candidate_duration = word.end_seconds - (
            current[0].start_seconds if current else word.start_seconds
        )
        if current and (
            len(current) >= MAX_WORDS_PER_CAPTION
            or (len(current) >= MIN_WORDS_PER_CAPTION and candidate_duration > MAX_CAPTION_SECONDS)
        ):
            groups.append(current)
            current = []
        current.append(word)
    if current:
        groups.append(current)
    if len(groups) > 1 and len(groups[-1]) == 1:
        if len(groups[-2]) + 1 <= MAX_WORDS_PER_CAPTION + 1:
            groups[-2].extend(groups.pop())
        else:
            groups[-1].insert(0, groups[-2].pop())
    return groups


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
    sentences: list[list[TimedWord]] = []
    sentence_words: list[TimedWord] = []
    for word in words:
        sentence_words.append(word)
        sentence_end = bool(re.search(r"[.!?…]$", word.text))
        if sentence_end:
            sentences.append(sentence_words)
            sentence_words = []
    if sentence_words:
        sentences.append(sentence_words)

    groups: list[list[TimedWord]] = []
    for sentence in sentences:
        groups.extend(_timed_groups(sentence))

    timings = [
        [
            max((group[0].start_seconds - 0.08) * time_scale, 0.0),
            max((group[-1].end_seconds + 0.04) * time_scale, 0.0),
        ]
        for group in groups
    ]
    for index in range(1, len(timings)):
        previous_timing = timings[index - 1]
        current_timing = timings[index]
        if current_timing[0] < previous_timing[1]:
            boundary = (current_timing[0] + previous_timing[1]) / 2
            previous_timing[1] = max(boundary - 0.001, previous_timing[0] + 0.18)
            current_timing[0] = max(boundary, previous_timing[1] + 0.001)

    blocks: list[str] = []
    for index, (group, timing) in enumerate(zip(groups, timings, strict=True), start=1):
        start = timing[0]
        end = max(timing[1], start + 0.18)
        text = " ".join(word.text.strip() for word in group).strip()
        blocks.append(f"{index}\n{_timestamp(start)} --> {_timestamp(end)}\n{text}\n")
    return "\n".join(blocks)


def _spoken_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    without_marks = "".join(
        character for character in normalized if not unicodedata.combining(character)
    )
    return "".join(re.findall(r"[a-z0-9]+", without_marks))


def reconcile_script_words(
    script: str,
    observed: tuple[TimedWord, ...],
) -> tuple[TimedWord, ...]:
    """Project observed timestamps onto the exact approved script tokens."""
    script_tokens = re.findall(r"\S+", script.strip())
    if not script_tokens or not observed:
        raise ValueError("script and observed words are required for reconciliation")
    script_keys = [_spoken_key(token) for token in script_tokens]
    observed_keys = [_spoken_key(word.text) for word in observed]
    script_stream = "".join(script_keys)
    observed_stream = "".join(observed_keys)
    if not script_stream or not observed_stream:
        raise ValueError("spoken word normalization produced an empty timeline")

    observed_character_owner = [
        word_index for word_index, key in enumerate(observed_keys) for _ in key
    ]
    script_character_owner = [
        token_index for token_index, key in enumerate(script_keys) for _ in key
    ]
    matched_observed_words: list[list[int]] = [[] for _ in script_tokens]
    matcher = SequenceMatcher(None, script_stream, observed_stream, autojunk=False)
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            script_owner = script_character_owner[block.a + offset]
            observed_owner = observed_character_owner[block.b + offset]
            matched_observed_words[script_owner].append(observed_owner)

    matched_characters = sum(block.size for block in matcher.get_matching_blocks())
    if matched_characters / max(len(script_stream), 1) < 0.9:
        raise ValueError("voice transcription differs too much from the approved script")

    reconciled: list[TimedWord | None] = []
    for token, owners in zip(script_tokens, matched_observed_words, strict=True):
        if owners:
            first = observed[min(owners)]
            last = observed[max(owners)]
            reconciled.append(TimedWord(token, first.start_seconds, last.end_seconds))
        else:
            reconciled.append(None)

    index = 0
    while index < len(reconciled):
        if reconciled[index] is not None:
            index += 1
            continue
        start = index
        while index < len(reconciled) and reconciled[index] is None:
            index += 1
        end = index
        previous_word = reconciled[start - 1] if start > 0 else None
        next_word = reconciled[end] if end < len(reconciled) else None
        previous_end = previous_word.end_seconds if previous_word else observed[0].start_seconds
        next_start = next_word.start_seconds if next_word else observed[-1].end_seconds
        step = max((next_start - previous_end) / (end - start), 0.04)
        for missing_index in range(start, end):
            offset = missing_index - start
            reconciled[missing_index] = TimedWord(
                script_tokens[missing_index],
                previous_end + offset * step,
                previous_end + (offset + 0.82) * step,
            )
    return tuple(word for word in reconciled if word is not None)


def aligned_scene_durations(
    plans: tuple[ScenePlan, ...],
    words: tuple[TimedWord, ...],
    *,
    target_duration: float,
    time_scale: float = 1.0,
) -> tuple[float, ...]:
    expected_words = sum(len(re.findall(r"\S+", plan.narration)) for plan in plans)
    if expected_words != len(words):
        raise ValueError("scene narration and aligned script word counts differ")
    boundaries = [0.0]
    cursor = 0
    for plan in plans[:-1]:
        cursor += len(re.findall(r"\S+", plan.narration))
        boundaries.append(min(words[cursor - 1].end_seconds * time_scale, target_duration))
    boundaries.append(target_duration)
    durations = tuple(
        max(boundaries[index + 1] - boundaries[index], 0.2) for index in range(len(plans))
    )
    adjustment = target_duration - sum(durations)
    return (*durations[:-1], durations[-1] + adjustment)
