"""
Broad "learning" questions: no server or software product is named ("Why is PowerVM different from VMware?",
"What is new in Power11?"). They are answered from two sources:

  * the IBM Power learning gems (collection rag_learning, doc_type=learning_gem): educational explanations
    written for sellers, each linking back to its world in the gamified learning app;
  * the announcement letters (doc_type=announcement, stored next to the Sales Manuals), for anything dated
    or product-specific that the gems do not say.

Retrieval, reranking and prompt building live here; the LLM call, the answer guard and the OpenSearch/embedding
clients are passed in by app.py so the module can be tested without them.
"""
import logging
import os

logger = logging.getLogger(__name__)

LEARNING_COLLECTION = 'rag_learning'
LEARNING_APP_URL = os.environ.get(
    'LEARNING_APP_URL', 'https://ibm-power-learning-app.2bjqq6sfqyg8.eu-gb.codeengine.appdomain.cloud').rstrip('/')

POOL_LEARNING = int(os.environ.get('LEARNING_POOL_K', '12'))
POOL_ANNOUNCEMENTS = int(os.environ.get('LEARNING_ANNOUNCEMENT_K', '8'))
TOP_K = int(os.environ.get('LEARNING_TOP_K', '5'))
# Cross-encoder score below which nothing retrieved is relevant (the question is not about IBM Power).
# Measured: on-topic questions score +2.5 to +4.8, off-topic ones -9 to -11.
MIN_SCORE = float(os.environ.get('LEARNING_MIN_SCORE', '-5'))
MAX_LEARNING_LINKS = 3
MAX_ANNOUNCEMENT_LINKS = 3


def _hybrid(client, index, embeddings_vector, query, k, doc_type=None):
    """Hybrid (kNN + BM25) search; doc_type restricts to one kind of chunk. Returns raw hits, [] on any error."""
    knn = {"vector": embeddings_vector, "k": k}
    text_match = {"match": {"text": query}}
    if doc_type:
        flt = {"term": {"metadata.doc_type.keyword": doc_type}}
        knn["filter"] = flt
        text_match = {"bool": {"must": [text_match], "filter": [flt]}}
    body = {
        "size": k,
        "_source": ["chunk_id", "text", "metadata"],
        "query": {"hybrid": {"queries": [{"knn": {"embedding": knn}}, text_match]}},
    }
    try:
        return client.search(index=index, body=body, params={"search_pipeline": "hybrid_pipeline"})['hits']['hits']
    except Exception as e:  # missing index, shard failures, ...
        logger.warning(f"Learning search failed on {index}: {e}")
        return []


def learning_candidates(client, index_name, embeddings, queries, k=POOL_LEARNING):
    """Gem chunks for every wording of the question, merged by chunk id."""
    out, seen = [], set()
    for q in queries:
        vector = embeddings.embed_query(q)
        for hit in _hybrid(client, index_name, vector, q, k):
            if hit['_id'] not in seen:
                seen.add(hit['_id'])
                out.append(hit)
    return out


def announcement_candidates(client, embeddings, query, k=POOL_ANNOUNCEMENTS, indices='rag_*'):
    """Announcement-letter chunks from every index. A hardware letter is stored once per family it applies to,
    so the same section can come back several times: keep one per (letter, section)."""
    vector = embeddings.embed_query(query)
    out, seen = [], set()
    for hit in _hybrid(client, indices, vector, query, k * 3, doc_type='announcement'):
        meta = hit['_source'].get('metadata', {})
        key = (meta.get('announcement_id'), meta.get('section_path'))
        if key not in seen:
            seen.add(key)
            out.append(hit)
        if len(out) >= k:
            break
    return out


def _kind(hit):
    return hit['_source'].get('metadata', {}).get('doc_type')


def select_context(prompt, learning_hits, announcement_hits, reranker, top_k=TOP_K):
    """Rerank both pools together and keep top_k. At least one gem is kept when there is any, because the answer
    links back to the learning app."""
    pool = list(learning_hits) + list(announcement_hits)
    if not pool:
        return []
    docs = [{'text': h['_source'].get('text', ''), 'hit': h} for h in pool]
    ranked = [d['hit'] for d in reranker.rerank(prompt, docs, top_k=top_k)]
    if learning_hits and not any(_kind(h) == 'learning_gem' for h in ranked):
        gem_docs = [d for d in docs if _kind(d['hit']) == 'learning_gem']
        ranked = ranked[:-1] + [reranker.rerank(prompt, gem_docs, top_k=1)[0]['hit']]
    return ranked


def best_score(prompt, hits, reranker):
    """Cross-encoder score of the single best chunk (None if the reranker gives no scores)."""
    docs = [{'text': h['_source'].get('text', '')} for h in hits]
    scored = reranker.rerank_with_scores(prompt, docs) if hasattr(reranker, 'rerank_with_scores') else None
    return max((s for _, s in scored), default=None) if scored else None


def learning_links(hits, limit=MAX_LEARNING_LINKS):
    """Links back to the gamified lessons behind the chosen gems (one per gem, best first)."""
    links, seen = [], set()
    for h in hits:
        m = h['_source'].get('metadata', {})
        if m.get('doc_type') != 'learning_gem' or m.get('gem_id') in seen:
            continue
        seen.add(m.get('gem_id'))
        links.append({'title': m.get('gem_name'), 'world': m.get('world_name'), 'url': m.get('source')})
        if len(links) >= limit:
            break
    return links


def announcement_links(hits, limit=MAX_ANNOUNCEMENT_LINKS):
    links, seen = [], set()
    for h in hits:
        m = h['_source'].get('metadata', {})
        if m.get('doc_type') != 'announcement' or m.get('announcement_id') in seen:
            continue
        seen.add(m.get('announcement_id'))
        links.append({'title': f"{m.get('announcement_id')} - {m.get('server_name')}", 'url': m.get('source')})
        if len(links) >= limit:
            break
    return links


def build_prompt(question, hits):
    parts = []
    for i, h in enumerate(hits, 1):
        label = 'IBM Power Learning note' if _kind(h) == 'learning_gem' else 'IBM announcement letter'
        parts.append(f"[Source {i}: {label}]\n{h['_source'].get('text', '')}")
    context = "\n\n".join(parts)
    return (
        "You are an expert on IBM Power systems answering a seller's broad question.\n\n"
        "Context. Each source is either an IBM Power Learning note (an educational explanation written for sellers) "
        "or an IBM announcement letter (official and dated):\n"
        f"{context}\n\n"
        f"Question: {question}\n\n"
        "Instructions:\n"
        "- Answer only from the context above, in your own words, in at most five sentences "
        "(or a list of at most eight short items when the answer is a list).\n"
        "- Prefer announcement letters for dates, availability and product facts, and learning notes for explanation "
        "and positioning. If an announcement gives a date, state it with the announcement number.\n"
        "- Do not copy passages word for word and do not use quotation marks.\n"
        "- If the context does not answer the question, say so and suggest naming a server model or software product.\n"
        "- Do not make up information.\n\n"
        "Answer:"
    )


def answer(question, rewrite, client, embeddings, reranker, llm_call, guard, learning_index, min_score=None):
    """Answer a broad question. Returns a response dict, or None when nothing relevant could be retrieved
    (the caller then falls back to its usual 'which server?' message).

    llm_call(prompt, temperature) -> str | None;  guard(answer, prompt) -> reason str | None.
    """
    try:
        if not client.indices.exists(index=learning_index):
            return None
    except Exception as e:
        logger.warning(f"Learning index check failed: {e}")
        return None

    queries = [question] + ([rewrite] if rewrite and rewrite.strip().lower() != question.strip().lower() else [])
    gems = learning_candidates(client, learning_index, embeddings, queries)
    letters = announcement_candidates(client, embeddings, rewrite or question)
    hits = select_context(question, gems, letters, reranker)
    logger.info(f"Learning RAG: {len(gems)} gem and {len(letters)} announcement candidates, {len(hits)} used")
    if not hits:
        return None
    score = best_score(question, hits, reranker)
    logger.info(f"Learning RAG best rerank score: {score}")
    floor = MIN_SCORE if min_score is None else min_score
    if score is not None and score < floor:
        logger.info(f"Learning RAG: best score {score:.2f} below {floor}, not answering from the learning notes")
        return None

    prompt = build_prompt(question, hits)
    content, rejected = None, False
    for temperature in (0.1, 0):
        candidate = llm_call(prompt, temperature)
        if not candidate:
            break
        bad = guard(candidate, prompt)
        if not bad:
            content = candidate
            break
        rejected = True
        logger.warning(f"Learning answer rejected: {bad}")
    if not content:
        top = hits[0]['_source'].get('text', '')[:1500]
        content = ("The language model returned an unreliable answer, so here is the most relevant passage instead:\n\n"
                   if rejected else "") + top

    return {
        'content': content,
        'learning_links': learning_links(hits),
        'announcement_links': announcement_links(hits),
        'chunks': [{'text': h['_source'].get('text', ''), 'metadata': h['_source'].get('metadata', {})} for h in hits],
    }
