import hashlib
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from packages.trends.schemas import NormalizedTrendSignal, RawTrendSignal

TRANSFORMATION_VERSION = "trend-normalization-v1"
TRACKING_QUERY_PREFIXES = ("utm_", "fbclid", "gclid", "si")
STOPWORDS = {
    "a",
    "as",
    "com",
    "da",
    "das",
    "de",
    "do",
    "dos",
    "e",
    "em",
    "na",
    "nas",
    "no",
    "nos",
    "o",
    "os",
    "para",
    "por",
    "que",
    "um",
    "uma",
}


def normalize_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_text = "".join(
        character for character in decomposed if not unicodedata.combining(character)
    )
    return " ".join(re.sub(r"[^a-zA-Z0-9]+", " ", ascii_text).lower().split())


def canonicalize_url(value: str) -> str:
    parts = urlsplit(value)
    query = urlencode(
        sorted(
            (key, item)
            for key, item in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith(TRACKING_QUERY_PREFIXES)
        )
    )
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


def extract_entities(title: str, keywords: tuple[str, ...]) -> tuple[str, ...]:
    candidates = [*keywords, *normalize_text(title).split()]
    normalized = {
        normalize_text(candidate)
        for candidate in candidates
        if len(normalize_text(candidate)) >= 3 and normalize_text(candidate) not in STOPWORDS
    }
    return tuple(sorted(normalized)[:20])


def normalize_signal(signal: RawTrendSignal) -> NormalizedTrendSignal:
    canonical_url = canonicalize_url(str(signal.url))
    stable_source_value = signal.external_id or canonical_url
    stable_key = hashlib.sha256(
        f"{signal.source_kind.value}:{stable_source_value}".encode()
    ).hexdigest()
    normalized_title = normalize_text(signal.title)

    return NormalizedTrendSignal(
        source_kind=signal.source_kind,
        stable_key=stable_key,
        external_id=signal.external_id,
        title=" ".join(signal.title.split()),
        normalized_title=normalized_title,
        canonical_url=canonical_url,
        category=normalize_text(signal.category) or "technology",
        captured_at=signal.captured_at,
        published_at=signal.published_at,
        author=signal.author,
        description=signal.description,
        country=signal.country.upper(),
        language=signal.language,
        metrics=signal.metrics,
        keywords=tuple(sorted({normalize_text(item) for item in signal.keywords if item.strip()})),
        risk_flags=tuple(sorted(set(signal.risk_flags))),
        entity_names=extract_entities(signal.title, signal.keywords),
    )
