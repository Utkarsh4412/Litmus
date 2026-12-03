"""HotpotQA metric and secondary-judge regressions."""

from unittest.mock import AsyncMock, Mock

import pytest

from benchmarking.answer_metrics import answer_scores, citation_scores, normalize_answer
from benchmarking.answers import Model, Reply, evaluate_answer
from benchmarking.dataset import Dataset, Query


@pytest.mark.parametrize(("prediction", "reference", "expected"), [
    ("  The Café!", "café", (1.0, 1.0)),
    ("New York City", "New York", (0.0, 0.8)),
    ("red red blue", "red red", (0.0, 0.8)),
    ("yes, with evidence", "yes", (0.0, 0.0)),
    ("no", "yes", (0.0, 0.0)),
    ("noanswer", "noanswer", (1.0, 1.0)),
    ("", "", (1.0, 0.0)),
])
def test_official_answer_scoring(prediction, reference, expected):
    assert answer_scores(prediction, reference) == expected


def test_normalization_preserves_non_ascii_punctuation_like_hotpotqa():
    assert normalize_answer("The café — open!") == "café — open"


def test_citation_projection_counts_visible_facts_and_invalid_handles():
    supporting = (("a", "Gold evidence."), ("b", "Second fact."))
    sentences = {"a": ("Gold evidence.", "Other sentence.", "Truncated evidence."), "b": ("Second fact.",)}
    actual = citation_scores(supporting, sentences, {"a": "Gold evidence. Other sentence. Truncated"}, 1)
    assert actual == (1 / 3, 0.5)
    assert citation_scores(supporting, sentences, {}, 0) == (0.0, 0.0)


@pytest.mark.asyncio
async def test_exact_match_guard_preserves_raw_judge_and_separate_evidence():
    query = Query("q", "Which genre?", "Thriller", ("a",), (("a", "Gold evidence."),), "bridge")
    dataset = Dataset("sha", {"a": ("Title", "Gold evidence.")}, (query,), (query,),
                      {"a": ("Gold evidence.",)})
    model = Mock(spec=Model)
    model.call = AsyncMock(side_effect=[
        Reply('{"answer":"Thriller","citations":[1]}', 10, 4, 0, 11.0),
        Reply('{"correct":false,"supported":false}', 8, 5, 0, 8.0),
    ])
    result = await evaluate_answer(model, dataset, query, ["a"], label="test", seed=42)
    assert (result["exact_match"], result["token_f1"]) == (1.0, 1.0)
    assert (result["citation_precision"], result["citation_recall"]) == (1.0, 1.0)
    assert result["correctness"] == 1.0
    assert result["judge_raw_correctness"] == 0.0
    assert result["judge_raw_supported"] == 0.0
    assert result["judge_verdict_source"] == "exact_match"
