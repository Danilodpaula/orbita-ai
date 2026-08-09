from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from packages.media.schemas import TimedWord

# The approved script remains the only text sent to TTS. These entries are pronunciation
# guidance for the provider and alignment aliases; they are never substitutions in the script.
PT_BR_PRONUNCIATION_LEXICON: dict[str, str] = {
    "API": "a-pê-i",
    "ChatGPT": "tchét gê-pê-tê",
    "IA": "i-á",
    "n8n": "ene oito ene",
    "OAuth": "ô-auth",
    "OpenAI": "ôu-pen êi-ai",
    "PostgreSQL": "póst-gres és-quê-éle",
    "TikTok": "tique-toque",
    "YouTube": "iú-túbi",
}


@dataclass(frozen=True, slots=True)
class PronunciationHint:
    term: str
    pt_br_pronunciation: str


@dataclass(frozen=True, slots=True)
class VoiceSegment:
    index: int
    text: str
    start_seconds: float
    end_seconds: float
    first_word_index: int
    last_word_index: int
    pronunciation_terms: tuple[str, ...] = ()

    def metadata(self) -> dict[str, object]:
        return asdict(self)


def _term_pattern(term: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)


def pronunciation_hints(text: str) -> tuple[PronunciationHint, ...]:
    return tuple(
        PronunciationHint(term=term, pt_br_pronunciation=pronunciation)
        for term, pronunciation in PT_BR_PRONUNCIATION_LEXICON.items()
        if _term_pattern(term).search(text)
    )


def pronunciation_terms(text: str) -> tuple[str, ...]:
    return tuple(hint.term for hint in pronunciation_hints(text))


def voice_instructions_with_lexicon(base_instructions: str, script: str) -> str:
    """Add pronunciation guidance without ever modifying the approved script."""
    hints = pronunciation_hints(script)
    if not hints:
        return base_instructions.strip()
    guide = "\n".join(
        f"- {hint.term}: pronuncie em pt-BR como {hint.pt_br_pronunciation}." for hint in hints
    )
    return (
        base_instructions.strip()
        + "\n\nGuia fonético controlado (não leia este guia e não altere nenhuma "
        "palavra do roteiro):\n" + guide
    )


def segment_voiceover(
    words: tuple[TimedWord, ...],
    *,
    maximum_words: int = 36,
    maximum_duration_seconds: float = 12.0,
    minimum_words_at_sentence_break: int = 8,
) -> tuple[VoiceSegment, ...]:
    if not words:
        raise ValueError("voice segmentation requires aligned words")
    if maximum_words < 2 or maximum_duration_seconds <= 0:
        raise ValueError("voice segmentation limits must be positive")

    groups: list[tuple[int, int]] = []
    start = 0
    for index, word in enumerate(words):
        word_count = index - start + 1
        duration = word.end_seconds - words[start].start_seconds
        sentence_break = bool(re.search(r"[.!?…]$", word.text))
        hard_limit = word_count >= maximum_words or duration >= maximum_duration_seconds
        natural_break = sentence_break and word_count >= minimum_words_at_sentence_break
        if hard_limit or natural_break:
            groups.append((start, index))
            start = index + 1
    if start < len(words):
        groups.append((start, len(words) - 1))

    if len(groups) > 1:
        last_start, last_end = groups[-1]
        if last_end - last_start + 1 < 3:
            previous_start, _ = groups[-2]
            groups[-2:] = [(previous_start, last_end)]

    return tuple(
        VoiceSegment(
            index=segment_index,
            text=" ".join(word.text for word in words[first : last + 1]),
            start_seconds=words[first].start_seconds,
            end_seconds=words[last].end_seconds,
            first_word_index=first,
            last_word_index=last,
            pronunciation_terms=pronunciation_terms(
                " ".join(word.text for word in words[first : last + 1])
            ),
        )
        for segment_index, (first, last) in enumerate(groups, start=1)
    )


def built_in_voice_evidence(*, model: str, voice: str) -> dict[str, object]:
    """Durable provenance for the configured provider voice, without a legal overclaim."""
    return {
        "provider": "openai",
        "model": model,
        "voice": voice,
        "voice_source": "provider-built-in-synthetic-voice",
        "license_basis": "active-provider-terms",
        "non_imitative": True,
        "real_person_reference": None,
    }
