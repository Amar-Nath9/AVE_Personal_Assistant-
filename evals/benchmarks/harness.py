"""Deterministic statistics for fixture and hardware observations."""
from collections import Counter
from math import ceil


def percentiles(values):
    samples = sorted(values)
    if not samples:
        raise ValueError("Expected nonempty latency cohort")
    return {name: samples[ceil(q * len(samples)) - 1] for name, q in (("p50", .5), ("p95", .95))}


def efficiency(rows):
    rows = list(rows)
    counts = Counter(tier for tier, *_ in rows)
    if not rows or set(counts) != {0, 1, 2}:
        raise ValueError("Missing routing cohort")
    return {
        "counts": dict(counts),
        "offload": (counts[0] + counts[1]) / len(rows),
        "cloud_tokens": {"input": sum(row[3][0] for row in rows), "output": sum(row[3][1] for row in rows)},
        "first_audio_ms": percentiles(row[1] for row in rows),
        "turn_ms": percentiles(row[2] for row in rows),
    }


def retrieval(query_rows):
    rows = list(query_rows)
    if not rows:
        raise ValueError("Expected nonempty retrieval cohort")
    recall = reciprocal = 0.0
    for ranked, relevant in rows:
        if not relevant:
            raise ValueError("Missing relevance judgment")
        ranked = tuple(dict.fromkeys(ranked))[:5]
        recall += len(set(ranked) & relevant) / len(relevant)
        reciprocal += next((1 / rank for rank, point in enumerate(ranked, 1) if point in relevant), 0)
    return {"recall_at_5": recall / len(rows), "mrr_at_5": reciprocal / len(rows)}
