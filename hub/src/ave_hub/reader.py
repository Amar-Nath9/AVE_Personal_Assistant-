"""Read-only conversion of untrusted text into bounded evidence."""
from uuid import uuid4

from ave_shared.operator_v1 import EvidenceFact


def extract(source, items):
    return tuple(EvidenceFact(source=source, ref=uuid4(), revision=item.revision,
                              fact=item.text[:256]) for item in items[:5])


async def knowledge(state, identity, query):
    from ave_shared.knowledge import KnowledgeSearchRequest
    from .search import find

    response = await find(state.store, state.projection, state.encode_query, identity,
                          KnowledgeSearchRequest(query=query, limit=5), admitted=True)
    return tuple(EvidenceFact(source="knowledge", ref=hit.point_id, revision=str(hit.revision),
                              fact=hit.text[:256]) for hit in response.hits)


def summarize(source, items):
    return "No results" if not items else extract(source, items)[0].fact
