from collections import defaultdict

import pytest
from qdrant_client import AsyncQdrantClient, models as q

from ave_hub.search import ranked_points
from ave_shared.knowledge import SparseWeights
from evals.benchmarks.harness import retrieval
from evals.benchmarks.report import fixture


@pytest.mark.m5_benchmark
async def test_frozen_qdrant_comparison(m5_report):
    corpus, queries, vectors = (fixture(name) for name in ("corpus", "queries", "vectors"))
    assert len(corpus) == 60 and len(queries) == 24
    selector = q.Filter(must=[q.FieldCondition(key="visibility", match=q.MatchValue(value="published"))])
    visible = {row["point"] for row in corpus if row["visibility"] == "published"}
    scores = defaultdict(lambda: defaultdict(list))
    client = AsyncQdrantClient(":memory:")
    try:
        await client.create_collection("fixture", vectors_config={
            "dense": q.VectorParams(size=384, distance=q.Distance.COSINE),
        }, sparse_vectors_config={"bm25": q.SparseVectorParams()})
        await client.upsert("fixture", [
            q.PointStruct(id=row["point"], vector={
                "dense": vectors["corpus"][str(row["point"])]["dense"],
                "bm25": q.SparseVector(**vectors["corpus"][str(row["point"])]["bm25"]),
            }, payload={"visibility": row["visibility"], "presence": row["presence"]})
            for row in corpus
        ])
        for query in queries:
            value = vectors["queries"][str(query["id"])]
            for arm in ("dense", "bm25", "rrf"):
                hits = await ranked_points(client, "fixture", value["dense"],
                                           SparseWeights(**value["bm25"]), selector, 5, arm=arm)
                assert all(item.id in visible for item in hits)
                assert all(item.payload["presence"] == "sleeping" for item in hits if item.id == 5)
                case = ([item.id for item in hits], set(query["relevant"]))
                scores[arm]["all"].append(case)
                scores[arm][query["stratum"]].append(case)
    finally:
        await client.close()
    summary = {arm: {stratum: {**retrieval(rows), "queries": len(rows)}
                     for stratum, rows in strata.items()} for arm, strata in scores.items()}
    m5_report["retrieval"] = summary
    assert summary["rrf"]["all"]["recall_at_5"] >= .8
    assert summary["rrf"]["all"]["mrr_at_5"] >= .75
