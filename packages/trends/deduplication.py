import hashlib

from packages.trends.normalization import STOPWORDS
from packages.trends.schemas import NormalizedTrendSignal


def title_tokens(title: str) -> set[str]:
    return {token for token in title.split() if len(token) >= 3 and token not in STOPWORDS}


def title_similarity(left: str, right: str) -> float:
    left_tokens = title_tokens(left)
    right_tokens = title_tokens(right)
    if not left_tokens or not right_tokens:
        return float(left == right)
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def assign_cluster_keys(
    signals: list[NormalizedTrendSignal],
    threshold: float = 0.62,
) -> dict[str, str]:
    representatives: list[NormalizedTrendSignal] = []
    assignments: dict[str, str] = {}

    for signal in sorted(signals, key=lambda item: item.stable_key):
        representative = next(
            (
                item
                for item in representatives
                if title_similarity(signal.normalized_title, item.normalized_title) >= threshold
            ),
            None,
        )
        if representative is None:
            representatives.append(signal)
            representative = signal
        assignments[signal.stable_key] = hashlib.sha256(
            representative.normalized_title.encode()
        ).hexdigest()

    return assignments
