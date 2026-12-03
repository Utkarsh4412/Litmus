"""Deterministic metrics following the official HotpotQA answer scorer."""

from __future__ import annotations

import re
import string
from collections import Counter

_PUNCTUATION = str.maketrans("", "", string.punctuation)
_ARTICLES = re.compile(r"\b(a|an|the)\b")
_SPECIAL = {"yes", "no", "noanswer"}


def normalize_answer(text: str) -> str:
    text = _ARTICLES.sub(" ", text.lower().translate(_PUNCTUATION))
    return " ".join(text.split())


def answer_scores(prediction: str, reference: str) -> tuple[float, float]:
    pred, gold = map(normalize_answer, (prediction, reference))
    exact_match = float(pred == gold)
    if pred != gold and (pred in _SPECIAL or gold in _SPECIAL):
        return exact_match, 0.0
    pred_tokens, gold_tokens = pred.split(), gold.split()
    overlap = sum((Counter(pred_tokens) & Counter(gold_tokens)).values())
    return exact_match, 2 * overlap / (len(pred_tokens) + len(gold_tokens)) if overlap else 0.0


def citation_scores(
    supporting: tuple[tuple[str, str], ...], sentences: dict[str, tuple[str, ...]],
    excerpts: dict[str, str], invalid_handles: int,
) -> tuple[float, float]:
    """Project passage handles to all complete source sentences in their visible bodies."""
    gold = set(supporting)
    predicted = set()
    for doc, body in excerpts.items():
        cursor = 0
        for sentence in sentences[doc]:
            if not body.startswith(sentence, cursor):
                break
            predicted.add((doc, sentence))
            cursor += len(sentence) + 1  # Corpus sentences are joined by one space.
    hits = len(gold & predicted)
    total = len(predicted) + invalid_handles
    return hits / total if total else 0.0, hits / len(gold) if gold else 0.0
