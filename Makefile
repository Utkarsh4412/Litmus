PYTHON ?= python
SUBSET ?= original
CANDIDATE ?= results/hotpotqa-wide-retrieval-local-ci-wide.json
GATE_REPORT ?= results/hotpotqa-wide-regression.json
NDCG_DROP ?= 0.02
RECALL_DROP ?= 0.02
ifeq ($(OS),Windows_NT)
BENCHMARK = pwsh -NoProfile -File tools/benchmark.ps1
QUICK = -Quick
else
BENCHMARK = $(PYTHON) tools/benchmark.py
QUICK = --quick
endif

.PHONY: benchmark benchmark-quick dataset benchmark-regression
benchmark:
	$(BENCHMARK)
benchmark-quick:
	$(BENCHMARK) $(QUICK)
dataset:
	$(PYTHON) -m tools.benchmarking.dataset --subset $(SUBSET)
benchmark-regression:
	$(PYTHON) tools/benchmark_regression.py --candidate "$(CANDIDATE)" --out "$(GATE_REPORT)" --ndcg-drop "$(NDCG_DROP)" --recall-drop "$(RECALL_DROP)"
