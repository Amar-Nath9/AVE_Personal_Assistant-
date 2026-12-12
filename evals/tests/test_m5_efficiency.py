import pytest

from ave_hub.router import classify
from evals.benchmarks.harness import percentiles, efficiency
from evals.benchmarks.report import fixture


@pytest.mark.m5_benchmark
def test_efficiency_fixture(m5_report):
    rows = [
        (classify(row["query"])[0], row["first"], row["total"], row["usage"])
        for row in fixture("workload")["completed"] for _ in range(row["count"])
    ]
    result = efficiency(rows)
    assert result["offload"] == 0.8
    assert result["cloud_tokens"] == {"input": 2000, "output": 400}
    assert result["first_audio_ms"] == {"p50": 400, "p95": 800}
    assert result["turn_ms"] == {"p50": 900, "p95": 1500}
    bars = fixture("workload")["interruptions"]
    mute = percentiles([bars["local_mute_ms"]] * bars["count"])
    cancel = percentiles([bars["worker_cancel_ms"]] * bars["count"])
    assert mute == {"p50": 20, "p95": 20}
    assert cancel == {"p50": 80, "p95": 80}
    m5_report.update(
        counts=result["counts"], offload=result["offload"],
        cloud_tokens={**result["cloud_tokens"], "calls": result["counts"][2], "missing_usage": 0},
        latency_ms={"first_audio": result["first_audio_ms"], "turn": result["turn_ms"],
                    "local_mute": mute, "worker_cancel": cancel},
    )
