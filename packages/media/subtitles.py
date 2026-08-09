from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from math import ceil

from packages.media.schemas import ScenePlan, TimedWord
from packages.media.voice import PT_BR_PRONUNCIATION_LEXICON

MIN_WORDS_PER_CAPTION = 2
MAX_WORDS_PER_CAPTION = 6
MAX_CAPTION_SECONDS = 2.4
MAX_CAPTION_LINES = 2
MAX_CHARACTERS_PER_LINE = 38
ASS_PLAY_RESOLUTION_X = 384
ASS_PLAY_RESOLUTION_Y = 288
CAPTION_ACCENT_COLOR = "#FF5A36"

_SRT_MARKUP = re.compile(r"<[^>]+>")
_TECHNICAL_SPOKEN_ALIASES = {
    "openay": "openai",
    "postgres": "postgresql",
    "postgressql": "postgresql",
    "tictoc": "tiktok",
    "yutube": "youtube",
}


@dataclass(frozen=True, slots=True)
class CaptionLayoutReport:
    valid: bool
    text_matches_script: bool
    block_count: int
    maximum_words: int
    maximum_lines: int
    maximum_duration_seconds: float
    horizontal_margin_px: int
    bottom_margin_px: int
    highlighted_terms: int
    reasons: tuple[str, ...] = ()

    def metadata(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "text_matches_script": self.text_matches_script,
            "block_count": self.block_count,
            "maximum_words": self.maximum_words,
            "maximum_lines": self.maximum_lines,
            "maximum_duration_seconds": self.maximum_duration_seconds,
            "horizontal_margin_px": self.horizontal_margin_px,
            "bottom_margin_px": self.bottom_margin_px,
            "highlighted_terms": self.highlighted_terms,
            "reasons": list(self.reasons),
        }


def _ass_margin(pixels: int, *, source: int, play_resolution: int) -> int:
    return ceil(pixels * play_resolution / source)


def caption_force_style(
    *,
    video_width: int,
    video_height: int,
    horizontal_safe_px: int = 120,
    bottom_safe_px: int = 360,
) -> str:
    margin_lr = _ass_margin(
        horizontal_safe_px,
        source=video_width,
        play_resolution=ASS_PLAY_RESOLUTION_X,
    )
    margin_v = _ass_margin(
        bottom_safe_px,
        source=video_height,
        play_resolution=ASS_PLAY_RESOLUTION_Y,
    )
    return (
        "FontName=Montserrat SemiBold,FontSize=14,PrimaryColour=&H00FFFFFF,"
        "OutlineColour=&H00101010,BackColour=&H70000000,BorderStyle=3,Outline=1,"
        f"Shadow=0,Alignment=2,MarginL={margin_lr},MarginR={margin_lr},MarginV={margin_v}"
    )


def controlled_highlight_terms(
    script: str,
    *,
    extra_terms: tuple[str, ...] = (),
    maximum_terms: int = 12,
) -> tuple[str, ...]:
    candidates = (*PT_BR_PRONUNCIATION_LEXICON.keys(), *extra_terms)
    selected: list[str] = []
    for term in sorted(candidates, key=len, reverse=True):
        normalized = " ".join(term.split())
        if not 2 <= len(normalized) <= 40:
            continue
        if normalized.casefold() in {value.casefold() for value in selected}:
            continue
        if re.search(rf"(?<!\w){re.escape(normalized)}(?!\w)", script, re.IGNORECASE):
            selected.append(normalized)
        if len(selected) >= maximum_terms:
            break
    return tuple(selected)


def _highlight_caption(text: str, terms: tuple[str, ...]) -> str:
    for term in sorted(terms, key=len, reverse=True):
        pattern = re.compile(rf"(?<!\w)({re.escape(term)})(?!\w)", re.IGNORECASE)
        if pattern.search(text):
            return pattern.sub(
                rf'<font color="{CAPTION_ACCENT_COLOR}"><b>\1</b></font>',
                text,
                count=1,
            )
    return text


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


def build_srt(
    script: str,
    duration_seconds: float,
    *,
    highlight_terms: tuple[str, ...] = (),
) -> str:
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
        blocks.append(
            f"{index}\n{_timestamp(cursor)} --> {_timestamp(end)}\n"
            f"{_highlight_caption(chunk, highlight_terms)}\n"
        )
        cursor = end
    return "\n".join(blocks)


def build_aligned_srt(
    words: tuple[TimedWord, ...],
    *,
    time_scale: float = 1.0,
    highlight_terms: tuple[str, ...] = (),
) -> str:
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
        text = _highlight_caption(
            " ".join(word.text.strip() for word in group).strip(),
            highlight_terms,
        )
        blocks.append(f"{index}\n{_timestamp(start)} --> {_timestamp(end)}\n{text}\n")
    return "\n".join(blocks)


def _seconds(timestamp: str) -> float:
    hours, minutes, remainder = timestamp.split(":")
    seconds, milliseconds = remainder.split(",")
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(milliseconds) / 1000


def validate_caption_layout(
    srt: str,
    *,
    expected_script: str,
    video_width: int = 1080,
    video_height: int = 1920,
    horizontal_safe_px: int = 120,
    bottom_safe_px: int = 360,
    margin_lr_ass: int | None = None,
    margin_v_ass: int | None = None,
) -> CaptionLayoutReport:
    blocks = [block for block in srt.strip().split("\n\n") if block.strip()]
    reasons: list[str] = []
    plain_blocks: list[str] = []
    maximum_words = 0
    maximum_lines = 0
    maximum_duration = 0.0
    highlighted_terms = 0
    previous_end = 0.0

    for block in blocks:
        lines = block.splitlines()
        if len(lines) < 3 or " --> " not in lines[1]:
            reasons.append("caption block is malformed")
            continue
        start_raw, end_raw = lines[1].split(" --> ", maxsplit=1)
        start = _seconds(start_raw)
        end = _seconds(end_raw)
        if start < previous_end - 0.002 or end <= start:
            reasons.append("caption timestamps overlap or are not increasing")
        previous_end = end
        maximum_duration = max(maximum_duration, end - start)
        marked_text = " ".join(lines[2:]).strip()
        highlighted_terms += marked_text.count("<font ")
        plain_text = " ".join(_SRT_MARKUP.sub("", marked_text).split())
        plain_blocks.append(plain_text)
        word_count = len(re.findall(r"\S+", plain_text))
        estimated_lines = max(1, ceil(len(plain_text) / MAX_CHARACTERS_PER_LINE))
        maximum_words = max(maximum_words, word_count)
        maximum_lines = max(maximum_lines, estimated_lines)
        if word_count > MAX_WORDS_PER_CAPTION:
            reasons.append("caption exceeds the controlled word limit")
        if estimated_lines > MAX_CAPTION_LINES:
            reasons.append("caption exceeds two estimated mobile lines")
        if end - start > MAX_CAPTION_SECONDS + 0.15:
            reasons.append("caption remains on screen longer than the legibility limit")
        if marked_text.count("<font ") > 1:
            reasons.append("caption highlights more than one controlled term")

    margin_lr = margin_lr_ass or _ass_margin(
        horizontal_safe_px,
        source=video_width,
        play_resolution=ASS_PLAY_RESOLUTION_X,
    )
    margin_v = margin_v_ass or _ass_margin(
        bottom_safe_px,
        source=video_height,
        play_resolution=ASS_PLAY_RESOLUTION_Y,
    )
    horizontal_margin = round(margin_lr * video_width / ASS_PLAY_RESOLUTION_X)
    bottom_margin = round(margin_v * video_height / ASS_PLAY_RESOLUTION_Y)
    if horizontal_margin < horizontal_safe_px:
        reasons.append("caption violates the horizontal platform safe zone")
    if bottom_margin < bottom_safe_px:
        reasons.append("caption violates the bottom platform safe zone")

    actual_spoken = _spoken_key(" ".join(plain_blocks))
    expected_spoken = _spoken_key(expected_script)
    text_matches_script = actual_spoken == expected_spoken
    if not text_matches_script:
        reasons.append("caption text differs from the approved script")
    if not blocks:
        reasons.append("subtitle file contains no caption blocks")

    unique_reasons = tuple(dict.fromkeys(reasons))
    return CaptionLayoutReport(
        valid=not unique_reasons,
        text_matches_script=text_matches_script,
        block_count=len(blocks),
        maximum_words=maximum_words,
        maximum_lines=maximum_lines,
        maximum_duration_seconds=round(maximum_duration, 3),
        horizontal_margin_px=horizontal_margin,
        bottom_margin_px=bottom_margin,
        highlighted_terms=highlighted_terms,
        reasons=unique_reasons,
    )


def _spoken_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    without_marks = "".join(
        character for character in normalized if not unicodedata.combining(character)
    )
    key = "".join(re.findall(r"[a-z0-9]+", without_marks))
    return _TECHNICAL_SPOKEN_ALIASES.get(key, key)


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
