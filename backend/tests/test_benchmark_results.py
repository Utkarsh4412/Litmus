"""The leaderboard accepts only measured, reproducible benchmark artifacts."""

import json


def test_only_published_benchmarks_are_returned(client, settings, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", str(tmp_path / "data"))
    results = tmp_path / "results"
    results.mkdir()
    (results / "audit.json").write_text(
        json.dumps({"record_type": "startup_and_quality_gate_audit"}), encoding="utf-8"
    )
    assert client.get("/eval/benchmark-results").json() == {"results": [], "invalid_files": 0}

    record = {
        "record_type": "benchmark",
        "schema_version": 1,
        "git_commit": "a" * 40,
        "dataset_version": "test-v1",
        "seed": 3,
        "models": {"embedding": "test-model"},
        "configuration": {"retrieval": "test"},
        "rows": [
            {"strategy": "dense", "p50_latency_ms": 40},
            {"strategy": "classic", "ndcg_at_10": 0.2},
            {"strategy": "graph", "ndcg_at_10": 0.5, "recall_at_10": 0.75,
             "answer_correctness": 0.5, "tokens_per_query": 123, "cost_usd_per_query": 0},
        ],
    }
    (results / "valid.json").write_text(json.dumps(record), encoding="utf-8")
    (results / "valid.md").write_text("# Measured results", encoding="utf-8")
    (results / "partial.json").write_text(json.dumps({**record, "seed": None}), encoding="utf-8")
    body = client.get("/eval/benchmark-results").json()
    assert body["invalid_files"] == 1
    published, = body["results"]
    assert published["file"] == "valid.json"
    assert published["artifacts"] == ["valid.json", "valid.md"]
    artifact_url = "/eval/benchmark-results/artifacts/"
    report = client.get(artifact_url + "valid.md")
    assert report.status_code == 200
    assert report.text == "# Measured results"
    assert report.headers["x-content-type-options"] == "nosniff"
    assert client.get(artifact_url + "audit.json").status_code == 404
    assert "configuration" not in published["benchmark"]
    assert [row["strategy"] for row in published["benchmark"]["rows"]] == [
        "graph", "classic", "dense",
    ]
    assert published["benchmark"]["rows"][-1]["ndcg_at_10"] is None
    assert published["benchmark"]["rows"][0]["recall_at_10"] == 0.75
    assert published["benchmark"]["rows"][0]["cost_usd_per_query"] == 0
