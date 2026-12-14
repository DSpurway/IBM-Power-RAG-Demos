"""
Consolidated RAG Backend Service with OpenSearch
Adapted from IBM project-ai-services implementation
Enhanced with hybrid query routing and reranking
"""

from flask import Flask, request, jsonify, Response
from flask_cors import CORS
import os
import re
import logging
import time
import hashlib
import numpy as np
import json
from datetime import datetime
from opensearchpy import OpenSearch, helpers
from langchain_community.embeddings import HuggingFaceEmbeddings
from langchain_community.document_loaders import PyPDFLoader
from langchain.text_splitter import CharacterTextSplitter
import requests

from docling_config import (
    USE_DOCLING,
    DOCLING_CHUNK_SIZE,
    DOCLING_CHUNK_OVERLAP,
    PDF_CHUNK_SIZE,
    docling_config_dict,
)

# Import hybrid query components
from query_classifier import QueryClassifier, QueryType
from table_lookup_service import TableLookupService
from reranker_service import RerankerService
from activation_feature_service import ActivationFeatureService
from physical_feature_service import PhysicalFeatureService
import power_performance_service
import rpq_service

app = Flask(__name__)

# Configure CORS
cors_origin = os.environ.get('CORS_ORIGIN', '*')
if cors_origin == '*':
    CORS(app)
else:
    CORS(app, origins=[cors_origin])

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Daily usage counts (no question text) and thumbs up/down feedback: /api/metrics, /api/feedback
import usage_metrics
usage_metrics.init_app(app)

# Optional web scraping support
try:
    from web_scraper import IBMDocsScraper, create_langchain_documents, IBMDocsScraperError
    WEB_SCRAPING_AVAILABLE = True
    logger.info("Web scraping module loaded successfully")
except ImportError:
    WEB_SCRAPING_AVAILABLE = False
    logger.warning("Web scraping module not available. Running in PDF-only mode.")

# Configuration from environment variables
OPENSEARCH_HOST = os.environ.get('OPENSEARCH_HOST', 'opensearch-service')
OPENSEARCH_PORT = int(os.environ.get('OPENSEARCH_PORT', '9200'))
OPENSEARCH_USERNAME = os.environ.get('OPENSEARCH_USERNAME', 'admin')
OPENSEARCH_PASSWORD = os.environ.get('OPENSEARCH_PASSWORD', 'admin')
OPENSEARCH_DB_PREFIX = os.environ.get('OPENSEARCH_DB_PREFIX', 'rag').lower()
OPENSEARCH_NUM_SHARDS = int(os.environ.get('OPENSEARCH_NUM_SHARDS', '1'))
OPENSEARCH_USE_SSL = os.environ.get('OPENSEARCH_USE_SSL', 'false').lower() == 'true'

# LLM Service Configuration
# Three LLM backends run side-by-side for comparison:
#   granite   — llama.cpp server, POST /completion          (port 8080)
#   tinyllama — llama.cpp server, POST /completion          (port 8080)
#   vllm      — vLLM/OpenAI-compatible, POST /v1/chat/completions (port 8000)
#   ollama    — Ollama/OpenAI-compatible, POST /v1/chat/completions (port 11434)

GRANITE_HOST = os.environ.get('GRANITE_HOST', os.environ.get('LLAMA_HOST', 'granite-service'))
GRANITE_PORT = os.environ.get('GRANITE_PORT', os.environ.get('LLAMA_PORT', '8080'))

# TinyLlama (Part 1 - demonstrates hallucinations) — llama.cpp format
TINYLLAMA_HOST = os.environ.get('TINYLLAMA_HOST', 'llama-service')
TINYLLAMA_PORT = os.environ.get('TINYLLAMA_PORT', '8080')

# vLLM service — OpenAI-compatible API on port 8000
# Deploy alongside granite/tinyllama for performance comparison
VLLM_HOST = os.environ.get('VLLM_HOST', 'vllm-service')
VLLM_PORT = os.environ.get('VLLM_PORT', '8000')

# Ollama service — OpenAI-compatible API on port 11434
OLLAMA_HOST = os.environ.get('OLLAMA_HOST', 'ollama-service')
OLLAMA_PORT = os.environ.get('OLLAMA_PORT', '11434')

# External OpenAI-compatible LLM (e.g. the shared Granite on Spyre). When LLM_BASE_URL is set it is
# used for answer generation unless the request names another backend, and for the feature-code answer.
LLM_BASE_URL = os.environ.get('LLM_BASE_URL', '').strip().rstrip('/')
LLM_MODEL = os.environ.get('LLM_MODEL', 'ibm-granite/granite-4.1-8b-fp8')

# Legacy support - default to Granite
LLAMA_HOST = GRANITE_HOST
LLAMA_PORT = GRANITE_PORT

PDF_DIR = os.environ.get('PDF_DIR', '/app/pdfs')

# Initialize OpenSearch client (lazy loading)
_opensearch_client = None

def get_opensearch_client():
    """Lazy load OpenSearch client"""
    global _opensearch_client
    if _opensearch_client is None:
        logger.info(f"Initializing OpenSearch client at {OPENSEARCH_HOST}:{OPENSEARCH_PORT} (SSL: {OPENSEARCH_USE_SSL})")
        _opensearch_client = OpenSearch(
            hosts=[{'host': OPENSEARCH_HOST, 'port': OPENSEARCH_PORT}],
            http_compress=True,
            use_ssl=OPENSEARCH_USE_SSL,
            http_auth=(OPENSEARCH_USERNAME, OPENSEARCH_PASSWORD) if OPENSEARCH_USE_SSL else None,
            verify_certs=False,
            ssl_show_warn=False
        )
        logger.info("OpenSearch client initialized successfully")
        _create_hybrid_pipeline()
    return _opensearch_client

# Initialize embeddings model (lazy loading)
_embeddings = None

def get_embeddings():
    """Lazy load embeddings model"""
    global _embeddings
    if _embeddings is None:
        logger.info("Loading embeddings model...")
        _embeddings = HuggingFaceEmbeddings(model_name="all-MiniLM-L6-v2")
        logger.info("Embeddings model loaded")
    return _embeddings

# Initialize hybrid query components (lazy loading)
_query_classifier = None
_table_lookup_service = None
_reranker_service = None

def get_query_classifier():
    """Lazy load query classifier"""
    global _query_classifier
    if _query_classifier is None:
        logger.info("Initializing query classifier")
        _query_classifier = QueryClassifier()
        logger.info("Query classifier initialized successfully")
    return _query_classifier

def get_table_lookup_service():
    """Lazy load table lookup service with OpenSearch backend"""
    global _table_lookup_service
    if _table_lookup_service is None:
        logger.info("Initializing table lookup service with OpenSearch")
        client = get_opensearch_client()
        embeddings = get_embeddings()
        _table_lookup_service = TableLookupService(
            opensearch_client=client,
            embeddings=embeddings,
            index_prefix=OPENSEARCH_DB_PREFIX
        )
        logger.info("Table lookup service initialized successfully")
    return _table_lookup_service

def get_reranker_service():
    """Lazy load reranker service"""
    global _reranker_service
    if _reranker_service is None:
        logger.info("Initializing reranker service (downloading model if needed)")
        _reranker_service = RerankerService()
        logger.info("Reranker service initialized successfully")
    return _reranker_service

_announcement_service = None

def get_announcement_service():
    """Lazy load announcement service"""
    global _announcement_service
    if _announcement_service is None:
        logger.info("Initializing announcement service")
        from announcement_service import AnnouncementScannerService
        client = get_opensearch_client()
        embeddings = get_embeddings()
        _announcement_service = AnnouncementScannerService(
            opensearch_client=client,
            embeddings_model=embeddings,
            scraper_url=os.getenv("SCRAPER_URL", "https://ibm-docs-scraper-enhanced.29bw00k1vhg4.eu-gb.codeengine.appdomain.cloud")
        )
        logger.info("Announcement service initialized successfully")
    return _announcement_service

def _generate_index_name(collection_name):
    """Generate OpenSearch index name from collection name"""
    hash_part = hashlib.md5(collection_name.encode()).hexdigest()
    return f"{OPENSEARCH_DB_PREFIX}_{hash_part}"


def _scope_pool_sizes(scope, pool_k, content_k):
    """(all-chunks pool, narrative-only pool) sizes for a question's retrieval scope.

    A general question (specs, requirements, overview) mostly needs narrative sections, so those get
    the big pool and the feature-code-dominated all-chunks pool shrinks to a safety net. A feature
    question is the other way round. Unknown scope = mixed = the configured sizes.
    """
    if scope == 'general':
        return max(pool_k // 4, 5), max(pool_k, content_k)
    if scope == 'feature':
        return pool_k, max(content_k // 4, 5)
    return pool_k, content_k


# Added to the RAG prompt for operating-system level questions, where the manual's lists are easy to misread
SOFTWARE_LEVEL_NOTE = """
- Each list headed "(one of these)" gives alternatives: any listed level, or a later one where it says "or later", meets the requirement. Say which list an answer comes from (for example "AIX LPAR with any I/O configuration" or "Virtual I/O only LPAR"). For "what level is needed" list each supported release with its lowest listed Technology Level, newest first, and give any condition shown (such as a service extension). For a "minimum" question use the oldest levels worked out below the context, if given.
- AIX levels read: "AIX 7.2 with the 7200-04 Technology Level" is release 7.2, Technology Level 4; a Service Pack adds two parts, e.g. 7200-04-06-2220 = TL 4, SP 6, built in year 22 week 20. IBM i uses Technology Refreshes (TR), e.g. "IBM i 7.3 TR5". If a printed level looks inconsistent (a release that does not match its service pack), quote it as printed and say it looks inconsistent."""

def _section_chunks(candidates, section, terms, limit=4):
    """Narrative chunks whose heading ends with `section`; if `terms` are given, only those mentioning one."""
    found = []
    for hit in candidates:
        source = hit['_source']
        if source.get('metadata', {}).get('section_type') != 'content_section':
            continue
        text = source.get('text', '')
        if not text.split('\n', 1)[0].strip().endswith(section):
            continue
        if terms and not any(term in text.lower() for term in terms):
            continue
        found.append(hit)
    return found[:limit]


_TITLE_WORD = re.compile(r"[a-z0-9]{4,}")


def _title_matches(candidates, rewrite, limit=2):
    """Narrative chunks whose heading shares at least two words with the keyword rewrite.

    The cross-encoder reranker is weak on short headings: "Which operating systems ..." ranks
    'Service environment' above 'Technical description > Software requirements', although the
    rewrite ("supported operating systems software requirements") names that heading. Few chunks
    only (limit), so the LLM context stays small.
    """
    words = set(_TITLE_WORD.findall(rewrite.lower()))
    scored = []
    for hit in candidates:
        source = hit['_source']
        if source.get('metadata', {}).get('section_type') != 'content_section':
            continue
        heading = set(_TITLE_WORD.findall(source.get('text', '').split('\n', 1)[0].lower()))
        overlap = len(words & heading)
        if overlap >= 2:
            scored.append((overlap, hit))
    scored.sort(key=lambda pair: -pair[0])
    return [hit for _, hit in scored[:limit]]


def _rag_candidates(client, index_name, embeddings, queries, pool_k, content_k):
    """Candidate chunks for RAG: for every query a hybrid search over all chunks (pool_k) plus one
    restricted to narrative sections (content_k), merged by chunk id.

    Feature-code chunks are ~90% of a family's index, so on their own they crowd the narrative
    sections (Abstract, Highlights, Operating environment, Software requirements) out of a small pool.
    """
    candidates, seen = [], set()
    narrative = {"term": {"metadata.section_type.keyword": "content_section"}}
    for query in queries:
        vector = embeddings.embed_query(query)
        for k, only_narrative in ((pool_k, False), (content_k, True)):
            knn = {"vector": vector, "k": k}
            text_match = {"match": {"text": query}}
            if only_narrative:
                knn["filter"] = narrative
                text_match = {"bool": {"must": [text_match], "filter": [narrative]}}
            body = {
                "size": k,
                "_source": ["chunk_id", "text", "metadata"],
                "query": {"hybrid": {"queries": [{"knn": {"embedding": knn}}, text_match]}},
            }
            try:
                hits = client.search(index=index_name, body=body,
                                     params={"search_pipeline": "hybrid_pipeline"})['hits']['hits']
            except Exception as e:
                logger.warning(f"RAG candidate search failed (narrative_only={only_narrative}): {e}")
                continue
            for hit in hits:
                if hit['_id'] not in seen:
                    seen.add(hit['_id'])
                    candidates.append(hit)
    return candidates

def _create_hybrid_pipeline():
    """Create hybrid search pipeline for combining dense and sparse results"""
    client = get_opensearch_client()
    pipeline_body = {
        "description": "Post-processor for hybrid search",
        "phase_results_processors": [
            {
                "normalization-processor": {
                    "normalization": {"technique": "min_max"},
                    "combination": {
                        "technique": "arithmetic_mean",
                        "parameters": {
                            "weights": [0.3, 0.7]  # Semantic heavy weights
                        }
                    }
                }
            }
        ]
    }
    try:
        client.search_pipeline.put(id="hybrid_pipeline", body=pipeline_body)
        logger.info("Hybrid search pipeline created successfully")
    except Exception as e:
        logger.warning(f"Hybrid pipeline may already exist: {e}")

def _setup_index(index_name, dim=384):
    """Setup OpenSearch index with k-NN configuration"""
    client = get_opensearch_client()
    
    if client.indices.exists(index=index_name):
        logger.info(f"Index {index_name} already exists")
        return
    
    logger.info(f"Creating new index {index_name} with dimension {dim}")
    
    index_body = {
        "settings": {
            "index": {
                "knn": True,
                "knn.algo_param.ef_search": 100,
                "number_of_shards": OPENSEARCH_NUM_SHARDS,
                'auto_expand_replicas': '0-all'
            }
        },
        "mappings": {
            "properties": {
                "chunk_id": {"type": "long"},
                "embedding": {
                    "type": "knn_vector",
                    "dimension": dim,
                    "method": {
                        "name": "hnsw",
                        "space_type": "cosinesimil",
                        "engine": "lucene",
                        "parameters": {
                            "ef_construction": 128,
                            "m": 24
                        }
                    }
                },
                "text": {
                    "type": "text",
                    "analyzer": "standard"
                },
                "metadata": {
                    "dynamic": "true",
                    "properties": {
                        "filename": {"type": "keyword"},
                        "doc_id": {"type": "keyword"},
                        "source": {"type": "keyword"},
                        "page_number": {"type": "integer"},
                        "chunk_index": {"type": "integer"},
                        "created_at": {"type": "date"},
                        "chapter": {"type": "text"},
                        "section": {"type": "text"},
                        "subsection": {"type": "text"},
                        "subsubsection": {"type": "text"},
                        "type": {"type": "keyword"},
                        "part_index": {"type": "integer"},
                        "processing_method": {"type": "keyword"},
                        # Same as the dynamic text mapping, but without date detection: it read "9242-21B"
                        # (the S1112's two MTMs) as a date and then rejected "9242-21T", so nothing was indexed
                        "mtm": {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 256}}},
                        "mtms": {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 256}}},
                        "family": {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 256}}}
                    }
                }
            }
        }
    }
    
    try:
        client.indices.create(index=index_name, body=index_body)
        logger.info(f"Index {index_name} created successfully")
    except Exception as e:
        logger.error(f"Failed to create index {index_name}: {e}")
        raise

def generate_chunk_id(doc_id, page_content):
    """Generate deterministic chunk ID"""
    base = f"{doc_id}||{page_content}"
    hash_digest = hashlib.md5(base.encode("utf-8")).hexdigest()
    chunk_int = int(hash_digest[:16], 16)
    chunk_id = chunk_int % (2**63)
    return np.int64(chunk_id)

# ============================================================================
# SOURCES (documents the assistant knows about)
# ============================================================================

from server_mtm_mapper import SOURCES_FILE, get_collection_name_for_family
from software_levels import MINIMUM_WORDS, oldest_levels, supported_releases
from software_product_lookup import (
    find_pids_in_query, is_software_query, search_by_name, software_collection as sw_collection,
)
from software_lifecycle_service import (
    SoftwareLifecycleService, is_software_lifecycle_query,
)
from software_licence_service import is_licence_move_query, lookup_move
from answer_guard import degenerate_reason
import answer_stream
import learning_service

# Best rerank score needed to answer a question that names a software product from the learning notes instead of
# asking which product (the unscoped default is learning_service.MIN_SCORE).
LEARNING_PICKER_MIN_SCORE = float(os.environ.get('LEARNING_PICKER_MIN_SCORE', '-3'))


def _learning_response(prompt, query_intent, start_time, min_score=None, n_predict=400):
    """Answer a broad question from the learning gems + announcement letters. Returns a Flask response, or None
    when nothing relevant enough was found (the caller carries on with its usual clarification)."""
    answer_stream.progress('Searching the learning notes and announcement letters')
    learned = learning_service.answer(
        prompt, query_intent.get('search_query'), get_opensearch_client(), get_embeddings(),
        get_reranker_service(), lambda p, t: _llm_complete(p, t, n_predict), degenerate_reason,
        _generate_index_name(learning_service.LEARNING_COLLECTION), min_score=min_score)
    if not learned:
        return None
    return jsonify({
        'success': True,
        'content': learned['content'],
        'query_type': 'learning_rag',
        'learning_links': learned['learning_links'],
        'announcement_links': learned['announcement_links'],
        'chunks_found': len(learned['chunks']),
        'chunks_used': learned['chunks'],
        'response_time_ms': int((time.time() - start_time) * 1000),
        'ai_services_used': ['opensearch', 'llm'],
        'processing_method': 'learning_rag',
    })


def _llm_complete(prompt_text, temperature, n_predict=400):
    """One non-streaming completion from the configured LLM (OpenAI-compatible when LLM_BASE_URL is set, else
    Ollama). Returns the text, or None when the call fails."""
    try:
        if LLM_BASE_URL:
            url = f"{LLM_BASE_URL}/v1/chat/completions"
            body = {"model": LLM_MODEL, "messages": [{"role": "user", "content": prompt_text}],
                    "temperature": temperature, "max_tokens": n_predict, "stream": False}
        else:
            url = f"http://{OLLAMA_HOST}:{OLLAMA_PORT}/api/chat"
            body = {"model": os.environ.get('OLLAMA_MODEL', 'granite4:latest'),
                    "messages": [{"role": "user", "content": prompt_text}], "stream": False,
                    "options": {"temperature": temperature, "num_predict": n_predict}}
        resp = answer_stream.post_llm(url, body, 180)
        resp.raise_for_status()
        data = resp.json()
        text = data['choices'][0]['message']['content'] if LLM_BASE_URL else data['message']['content']
        return text.strip() or None
    except Exception as e:
        logger.warning(f"LLM call failed: {e}")
        return None


@app.route('/api/sources', methods=['GET'])
def list_sources():
    """Read-only list of documentation sets and the IBM pages in them.

    The list comes from sources.json (generated from the scraped corpus by
    laptop-scraper/make_sources.py). 'chunks' is the number of chunks currently
    indexed for the source, or null if OpenSearch can't be queried.
    """
    try:
        with open(SOURCES_FILE, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return jsonify({'error': 'sources.json not found'}), 404

    try:
        client = get_opensearch_client()
    except Exception as e:
        logger.warning(f"/api/sources: OpenSearch unavailable, chunk counts omitted: {e}")
        client = None

    for doc_set in data.get('sets', []):
        for source in doc_set.get('sources', []):
            chunks = None
            if client is not None:
                try:
                    index_name = _generate_index_name(get_collection_name_for_family(source['family']))
                    if client.indices.exists(index=index_name):
                        chunks = client.count(index=index_name)['count']
                    else:
                        chunks = 0
                except Exception as e:
                    logger.warning(f"/api/sources: count failed for {source['family']}: {e}")
            source['chunks'] = chunks
    return jsonify(data)



# ============================================================================
# COLLECTION MANAGEMENT ENDPOINTS
# ============================================================================

@app.route('/api/collections', methods=['GET'])
def list_collections():
    """List all collections (OpenSearch indices) with MTM-based reverse mapping and document counts"""
    try:
        client = get_opensearch_client()
        
        # Get all indices - try with and without prefix
        try:
            indices = client.indices.get(index=f"{OPENSEARCH_DB_PREFIX}_*")
            logger.info(f"Found {len(indices)} indices with prefix '{OPENSEARCH_DB_PREFIX}_*'")
        except Exception as e:
            logger.warning(f"No indices found with prefix '{OPENSEARCH_DB_PREFIX}_*': {e}")
            # Try getting all indices
            try:
                indices = client.indices.get(index="*")
                logger.info(f"Found {len(indices)} total indices (no prefix filter)")
            except Exception as e2:
                logger.error(f"Failed to get any indices: {e2}")
                indices = {}
        
        # Build a reverse mapping: try to match hashed index names to known collection names.
        # Sales Manual collections are per family (rag_family_9009_02, ...); the MTMs come from
        # sources.json. Other collections (e.g. Harry Potter) are excluded.
        from server_mtm_mapper import MTM_FAMILY_MAP
        # One MTM per family is enough: MTMs of the same family share one collection.
        known_mtms = list({family: mtm for mtm, family in MTM_FAMILY_MAP.items()}.values())
        
        collections_map = {}
        collections_details = {}
        index_names = list(indices.keys())
        
        logger.info(f"All index names found: {index_names}")
        
        # Build a map of all possible collection names to their expected hashed index names
        mtm_to_expected_index = {}
        from server_mtm_mapper import get_collection_name_for_mtm
        for mtm in known_mtms:
            collection_name = get_collection_name_for_mtm(mtm)
            expected_index = _generate_index_name(collection_name)
            mtm_to_expected_index[mtm] = {
                'collection_name': collection_name,
                'expected_index': expected_index
            }
        
        # Add announcements collection
        ann_expected_index = _generate_index_name("rag_power_announcements")
        mtm_to_expected_index["ANNOUNCEMENTS"] = {
            'collection_name': "rag_power_announcements",
            'expected_index': ann_expected_index
        }
        
        logger.info(f"Expected index mappings: {mtm_to_expected_index}")
        
        # Filter out non-Sales Manual collections (like Harry Potter)
        # Only process MTM-based collections for Sales Manual servers
        sales_manual_indices = []
        other_indices = []
        
        for index_name in index_names:
            # Check if this is a Sales Manual MTM-based index
            is_sales_manual = False
            matched_mtm = None
            
            for mtm, mapping in mtm_to_expected_index.items():
                if index_name == mapping['expected_index']:
                    is_sales_manual = True
                    matched_mtm = mtm
                    break
            
            if is_sales_manual:
                sales_manual_indices.append(index_name)
                logger.info(f"Index {index_name} matched to MTM {matched_mtm}")
            else:
                other_indices.append(index_name)
                logger.info(f"Index {index_name} is not a Sales Manual index")
        
        logger.info(f"Found {len(sales_manual_indices)} Sales Manual indices and {len(other_indices)} other indices")
        
        # Try to match each known key (MTM or ANNOUNCEMENTS) to its hashed index and get document count
        keys_to_check = known_mtms + ["ANNOUNCEMENTS"]
        for key in keys_to_check:
            mapping = mtm_to_expected_index[key]
            collection_name = mapping['collection_name']
            expected_index = mapping['expected_index']
            
            logger.info(f"Checking key {key}: collection={collection_name}, expected_index={expected_index}, exists={expected_index in index_names}")
            
            if expected_index in index_names:
                # Get document count for this index
                try:
                    count_response = client.count(index=expected_index)
                    doc_count = count_response.get('count', 0)
                    
                    logger.info(f"Key {key} index {expected_index} has {doc_count} documents")
                    
                    # Include even if it has 0 documents (to show it exists but is empty)
                    collections_map[key] = expected_index
                    collections_details[key] = {
                        'index_name': expected_index,
                        'document_count': doc_count,
                        'collection_name': collection_name
                    }
                    
                    if doc_count > 0:
                        logger.info(f"✓ Found indexed key {key}: {doc_count} documents in {expected_index}")
                    else:
                        logger.warning(f"⚠ Key {key} index exists but has 0 documents: {expected_index}")
                        
                except Exception as count_error:
                    logger.error(f"Error getting count for {key} ({expected_index}): {count_error}")
            else:
                logger.info(f"✗ Key {key} not found (expected index: {expected_index})")
        
        logger.info(f"Final result: {len(collections_map)} MTMs found with indices")
        logger.info(f"MTMs with documents: {[mtm for mtm, details in collections_details.items() if details['document_count'] > 0]}")
        
        return jsonify({
            'success': True,
            'collections': index_names,  # All indices (including Harry Potter) for backward compatibility
            'sales_manual_collections': sales_manual_indices,  # Only Sales Manual indices
            'other_collections': other_indices,  # Other collections (Harry Potter, etc.)
            'collections_map': collections_map,  # MTM -> index_name mapping (Sales Manual only)
            'collections_details': collections_details,  # MTM -> detailed info including doc count (Sales Manual only)
            'debug_info': {
                'opensearch_prefix': OPENSEARCH_DB_PREFIX,
                'total_indices': len(index_names),
                'expected_mappings_sample': {k: v for k, v in list(mtm_to_expected_index.items())[:3]}
            }
        })
    except Exception as e:
        logger.error(f"Error listing collections: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({'error': str(e), 'collections': [], 'collections_map': {}, 'collections_details': {}}), 500

@app.route('/api/collections/<collection_name>', methods=['DELETE'])
def drop_collection(collection_name):
    """Drop a specific collection (delete OpenSearch index)"""
    try:
        client = get_opensearch_client()
        index_name = _generate_index_name(collection_name)
        
        logger.info(f"Dropping collection: {collection_name} (index: {index_name})")
        
        if client.indices.exists(index=index_name):
            client.indices.delete(index=index_name)
            logger.info(f"Collection {collection_name} dropped successfully")
            return jsonify({
                'success': True,
                'message': f'Collection {collection_name} dropped successfully'
            })
        else:
            return jsonify({
                'success': False,
                'message': f'Collection {collection_name} does not exist'
            }), 404
            
    except Exception as e:
        logger.error(f"Error dropping collection: {e}")
        return jsonify({'error': str(e)}), 500

# ============================================================================
# PDF LOADING ENDPOINT
# ============================================================================

@app.route('/api/load-pdf', methods=['POST'])
def load_pdf():
    """Load a PDF into OpenSearch"""
    try:
        data = request.get_json()
        server_name = data.get('server_name')
        collection_name = data.get('collection_name', 'sales_manuals')

        if not server_name:
            return jsonify({'error': 'server_name is required'}), 400

        pdf_path = os.path.join(PDF_DIR, f"{server_name}.pdf")

        if not os.path.exists(pdf_path):
            return jsonify({'error': f'PDF not found: {pdf_path}'}), 404

        logger.info(f"Loading PDF: {pdf_path}")
        logger.info(f"Docling configuration: {docling_config_dict()}")

        processing_method = 'pypdf'
        processed_chunks = []

        if USE_DOCLING:
            try:
                from docling_converter import convert_pdf_chunked
                from hierarchical_chunker import chunk_with_hierarchy

                logger.info("USE_DOCLING enabled. Processing with Docling.")
                docling_doc = convert_pdf_chunked(pdf_path, chunk_size=PDF_CHUNK_SIZE)
                processed_chunks = chunk_with_hierarchy(
                    docling_doc,
                    max_tokens=DOCLING_CHUNK_SIZE,
                    overlap=DOCLING_CHUNK_OVERLAP
                )
                processing_method = 'docling'
            except Exception as docling_error:
                logger.exception(
                    f"Docling conversion failed for {pdf_path}. Falling back to PyPDF. Error: {docling_error}"
                )

        if not processed_chunks:
            logger.info("Processing PDF with PyPDF fallback.")
            loader = PyPDFLoader(pdf_path)
            docs = loader.load()

            text_splitter = CharacterTextSplitter(
                separator="\n",
                chunk_size=DOCLING_CHUNK_SIZE,
                chunk_overlap=0
            )
            docs = text_splitter.split_documents(docs)

            for i, doc in enumerate(docs):
                processed_chunks.append({
                    "text": doc.page_content,
                    "metadata": {
                        "filename": f"{server_name}.pdf",
                        "doc_id": server_name,
                        "source": doc.metadata.get('source', ''),
                        "page_number": doc.metadata.get('page', i),
                        "chunk_index": i,
                        "created_at": datetime.utcnow().isoformat(),
                        "chapter": None,
                        "section": None,
                        "subsection": None,
                        "subsubsection": None,
                        "type": "text",
                        "part_index": 0,
                        "processing_method": "pypdf"
                    }
                })

        logger.info(f"Prepared {len(processed_chunks)} chunks using {processing_method}")

        embeddings = get_embeddings()
        index_name = _generate_index_name(collection_name)
        _setup_index(index_name)

        client = get_opensearch_client()
        actions = []

        for i, chunk in enumerate(processed_chunks):
            page_content = chunk.get("text", "")
            if not page_content.strip():
                continue

            doc_id = server_name
            chunk_id = generate_chunk_id(doc_id, page_content)
            embedding = embeddings.embed_query(page_content)

            chunk_metadata = chunk.get("metadata", {})
            metadata = {
                "filename": chunk_metadata.get("filename", f"{server_name}.pdf"),
                "doc_id": chunk_metadata.get("doc_id", doc_id),
                "source": chunk_metadata.get("source", processing_method),
                "page_number": chunk_metadata.get("page_number", i),
                "chunk_index": i,
                "created_at": chunk_metadata.get("created_at", datetime.utcnow().isoformat()),
                "chapter": chunk_metadata.get("chapter"),
                "section": chunk_metadata.get("section"),
                "subsection": chunk_metadata.get("subsection"),
                "subsubsection": chunk_metadata.get("subsubsection"),
                "type": chunk_metadata.get("type", "text"),
                "part_index": chunk_metadata.get("part_index", 0),
                "processing_method": processing_method
            }

            actions.append({
                "_index": index_name,
                "_id": str(chunk_id),
                "_source": {
                    "chunk_id": chunk_id,
                    "embedding": embedding,
                    "text": page_content,
                    "metadata": metadata
                }
            })

        success_count, errors = helpers.bulk(
            client,
            actions,
            stats_only=False,
            raise_on_error=False,
            refresh=True
        )

        if errors:
            logger.error(f"Some chunks failed to insert: {len(errors)} errors")
            return jsonify({
                'success': False,
                'error': 'Some chunks failed to insert',
                'chunks_inserted': success_count,
                'chunks_failed': len(errors),
                'method': processing_method
            }), 500

        logger.info(f"Successfully loaded {server_name} into collection {collection_name}")

        return jsonify({
            'success': True,
            'message': f'Successfully loaded {server_name}',
            'chunks': len(actions),
            'collection': collection_name,
            'method': processing_method
        })

    except Exception as e:
        logger.error(f"Error loading PDF: {e}")
        return jsonify({'error': str(e)}), 500
@app.route('/api/load-pdf-url', methods=['POST'])
def load_pdf_url():
    """Load a PDF from a URL into OpenSearch using simple PyPDF approach"""
    try:
        data = request.get_json()
        pdf_url = data.get('pdf_url')
        collection_name = data.get('collection_name', 'demo')
        chunk_size = data.get('chunk_size', 768)
        
        if not pdf_url:
            return jsonify({'error': 'pdf_url is required'}), 400
        
        logger.info(f"Downloading PDF from URL: {pdf_url}")
        
        # Download PDF to temporary file
        import tempfile
        response = requests.get(pdf_url, timeout=60)
        response.raise_for_status()
        
        with tempfile.NamedTemporaryFile(delete=False, suffix='.pdf') as tmp_file:
            tmp_file.write(response.content)
            tmp_pdf_path = tmp_file.name
        
        try:
            logger.info(f"Loading PDF with PyPDFLoader: {tmp_pdf_path}")
            loader = PyPDFLoader(tmp_pdf_path)
            docs = loader.load()
            
            # Split documents into chunks (matching notebook approach)
            text_splitter = CharacterTextSplitter(
                separator="\n",
                chunk_size=chunk_size,
                chunk_overlap=0
            )
            docs = text_splitter.split_documents(docs)
            
            logger.info(f"Split into {len(docs)} chunks")
            
            # Get embeddings
            embeddings = get_embeddings()
            index_name = _generate_index_name(collection_name)
            _setup_index(index_name)
            
            client = get_opensearch_client()
            actions = []
            
            for i, doc in enumerate(docs):
                page_content = doc.page_content
                if not page_content.strip():
                    continue
                
                chunk_id = generate_chunk_id(collection_name, page_content)
                embedding = embeddings.embed_query(page_content)
                
                metadata = {
                    "filename": pdf_url.split('/')[-1],
                    "doc_id": collection_name,
                    "source": pdf_url,
                    "page_number": doc.metadata.get('page', i),
                    "chunk_index": i,
                    "created_at": datetime.utcnow().isoformat(),
                    "type": "text",
                    "processing_method": "pypdf"
                }
                
                actions.append({
                    "_index": index_name,
                    "_id": str(chunk_id),
                    "_source": {
                        "chunk_id": chunk_id,
                        "embedding": embedding,
                        "text": page_content,
                        "metadata": metadata
                    }
                })
            
            success_count, errors = helpers.bulk(
                client,
                actions,
                stats_only=False,
                raise_on_error=False,
                refresh=True
            )
            
            if errors:
                logger.error(f"Some chunks failed to insert: {len(errors)} errors")
                return jsonify({
                    'success': False,
                    'error': 'Some chunks failed to insert',
                    'chunks_inserted': success_count,
                    'chunks_failed': len(errors)
                }), 500
            
            logger.info(f"Successfully loaded PDF from URL into collection {collection_name}")
            
            return jsonify({
                'success': True,
                'message': f'Successfully loaded PDF from URL',
                'chunks': len(actions),
                'collection': collection_name,
                'url': pdf_url
            })
            
        finally:
            # Clean up temporary file
            os.unlink(tmp_pdf_path)
    
    except Exception as e:
        logger.error(f"Error loading PDF from URL: {e}")
        return jsonify({'error': str(e)}), 500


# ============================================================================
# SEARCH ENDPOINT
# ============================================================================

@app.route('/api/search', methods=['POST'])
def search():
    """
    Enhanced search with hybrid query routing and reranking
    Routes queries to appropriate handler based on classification
    """
    try:
        data = request.get_json()
        question = data.get('question')
        collection_name = data.get('collection_name', 'sales_manuals')
        k = data.get('k', 5)  # Increased default for reranking
        mode = data.get('mode', 'hybrid')  # dense, sparse, or hybrid
        use_reranking = data.get('use_reranking', True)  # Enable reranking by default
        
        if not question:
            return jsonify({'error': 'question is required'}), 400
        
        logger.info(f"Searching in collection {collection_name} for: {question}")
        
        # Determine if this is a simple collection (like Harry Potter) or complex (sales manuals)
        # Check if collection is in the sales manual collections by checking if it's in the MTM mapping
        is_sales_manual_collection = False
        
        # Method 1: Check if it's in the known MTM format (starts with rag_ and is a hash)
        if collection_name.startswith('rag_') and len(collection_name) > 10:
            # This is likely a sales manual collection (hashed format)
            is_sales_manual_collection = True
            logger.info(f"Detected sales manual collection (hashed format): {collection_name}")
        # Method 2: Check for explicit sales_manual or ibm_power_ prefix
        elif 'sales_manual' in collection_name.lower() or collection_name.startswith('ibm_power_'):
            is_sales_manual_collection = True
            logger.info(f"Detected sales manual collection (named format): {collection_name}")
        
        # Step 1: Classify the query and extract entities (only for sales manual collections)
        classification = None
        if is_sales_manual_collection:
            classifier = get_query_classifier()
            classification = classifier.get_query_intent(question)
            
            logger.info(f"Query classified as: {classification['query_type']}")
            logger.info(f"Entities: server_model={classification.get('server_model')}, mtm={classification.get('mtm')}, lifecycle_field={classification.get('lifecycle_field')}")
        else:
            # Simple collection - skip classification, use basic RAG
            logger.info(f"Simple collection detected, skipping classification")
            classification = {
                'query_type': 'rag',
                'original_query': question,
                'server_model': None,
                'mtm': None,
                'feature_code': None,
                'lifecycle_field': None
            }
            # Use dense search by default for simple collections (more reliable)
            if mode == 'hybrid':
                mode = 'dense'
                logger.info(f"Switching to dense mode for simple collection")
        
        # Step 2: Route based on classification
        if classification['query_type'] == 'table_lookup':
            # Direct table lookup from OpenSearch - no LLM generation needed
            server_model = classification.get('server_model')
            
            if not server_model:
                return jsonify({
                    'success': False,
                    'error': 'Could not identify server model in query',
                    'query_type': 'table_lookup',
                    'classification': classification
                }), 400
            
            table_service = get_table_lookup_service()
            result = table_service.lookup(
                server_model=server_model,
                field=classification.get('lifecycle_field'),
                collection_name=collection_name,
                server_mtm=classification.get('mtm')
            )
            
            if not result.get('success'):
                # If lookup fails, return error
                return jsonify({
                    'success': False,
                    'error': result.get('error', 'Table lookup failed'),
                    'query_type': 'table_lookup',
                    'classification': classification
                }), 404
            
            return jsonify({
                'success': True,
                'query_type': 'table_lookup',
                'results': [{
                    'content': result['answer'],
                    'table_data': result.get('table_data'),  # Raw table text for display
                    'metadata': {
                        'source': result.get('source', 'sales_manual'),
                        'source_url': result.get('source_url'),  # Link to sales manual
                        'source_filename': result.get('source_filename'),
                        'server_model': result.get('server_model'),
                        'mtm': result.get('mtm'),
                        'field': result.get('field'),
                        'chunks_found': result.get('chunks_found', 0)
                    },
                    'score': 1.0
                }],
                'count': 1,
                'classification': classification,
                'table_lookup': True  # Flag to indicate this is a direct table lookup
            })
        
        elif classification['query_type'] == 'activation_lookup':
            # Activation feature lookup - vector search + structured extraction
            logger.info("Processing activation feature query")
            
            # Use vector search to find activation-related chunks
            embeddings = get_embeddings()
            client = get_opensearch_client()
            index_name = _generate_index_name(collection_name)
            
            if not client.indices.exists(index=index_name):
                return jsonify({'error': f'Collection {collection_name} does not exist'}), 404
            
            # Generate query embedding
            query_vector = embeddings.embed_query(question)
            
            # Search for activation-related chunks (get more candidates)
            search_body = {
                "size": 20,  # Get more chunks to find all activation features
                "_source": ["chunk_id", "text", "metadata"],
                "query": {
                    "bool": {
                        "must": [
                            {
                                "knn": {
                                    "embedding": {
                                        "vector": query_vector,
                                        "k": 20
                                    }
                                }
                            }
                        ],
                        "should": [
                            {"match": {"text": "activation"}},
                            {"match": {"text": "activations"}},
                            {"match": {"text": "memory activation"}},
                            {"match": {"text": "processor activation"}}
                        ],
                        "minimum_should_match": 1
                    }
                }
            }
            
            response = client.search(index=index_name, body=search_body)
            hits = response['hits']['hits']
            
            logger.info(f"Found {len(hits)} potential activation chunks")
            
            # Extract activation features from chunks
            # Process one feature description at a time to avoid repeated Granite timeouts
            activation_service = ActivationFeatureService(max_llm_calls=1)
            chunks = [{'text': hit['_source']['text'], 'metadata': hit['_source'].get('metadata', {})}
                     for hit in hits]
            
            features = activation_service.extract_features_from_chunks(chunks)
            
            if not features:
                # Provide context-aware response based on server type
                server_model = classification.get('server_model', 'unknown')
                is_small_system = server_model and (
                    server_model.startswith('S10') or
                    server_model.startswith('L10') or
                    server_model.startswith('S9') and len(server_model) == 4
                )
                
                if is_small_system:
                    answer = (
                        f"The IBM Power {server_model} is a scale-out system with fixed processor and memory configurations. "
                        f"These systems typically do not offer processor or memory activation features. "
                        f"All processors and memory are included in the base configuration."
                    )
                else:
                    answer = (
                        f"I couldn't find any activation features in the sales manual for the IBM Power {server_model}. "
                        f"This could mean this model doesn't support processor/memory activations, or the data needs to be re-ingested."
                    )
                
                return jsonify({
                    'success': True,
                    'query_type': 'activation_lookup',
                    'answer': answer,
                    'features': [],
                    'summary': {
                        'total': 0,
                        'available': 0,
                        'discontinued': 0
                    },
                    'results': [{
                        'content': answer,
                        'metadata': {
                            'source': 'sales_manual',
                            'total_features': 0,
                            'available_features': 0,
                            'discontinued_features': 0
                        },
                        'score': 1.0
                    }],
                    'count': 0,
                    'classification': classification,
                    'activation_lookup': True,
                    'chunks_searched': len(hits)
                })
            
            # Format the results
            summary = activation_service.format_activation_summary(features, question)
            answer = activation_service.generate_activation_answer(features, question)
            
            # Extract source URL from chunk metadata (if available)
            source_url = None
            source_filename = None
            for hit in hits:
                metadata = hit['_source'].get('metadata', {})
                if metadata.get('source'):
                    source_url = metadata['source']
                    source_filename = metadata.get('filename') or metadata.get('source_filename')
                    break  # Use first available source
            
            # Build metadata with source information
            result_metadata = {
                'source': 'sales_manual',
                'total_features': len(features),
                'available_features': summary['summary']['available'],
                'discontinued_features': summary['summary']['discontinued']
            }
            
            if source_url:
                result_metadata['source_url'] = source_url
                logger.info(f"Including source URL in activation response: {source_url}")
            if source_filename:
                result_metadata['source_filename'] = source_filename
            
            return jsonify({
                'success': True,
                'query_type': 'activation_lookup',
                'answer': answer,
                'features': summary['features'],
                'categories': summary['categories'],
                'summary': summary['summary'],
                'results': [{
                    'content': answer,
                    'metadata': result_metadata,
                    'score': 1.0
                }],
                'count': len(features),
                'classification': classification,
                'activation_lookup': True
            })
        
        elif classification['query_type'] == 'physical_feature_lookup':
            # Physical feature lookup (processors, memory - non-activation)
            logger.info("Processing physical feature query")
            
            # Use vector search to find physical feature chunks
            embeddings = get_embeddings()
            client = get_opensearch_client()
            index_name = _generate_index_name(collection_name)
            
            if not client.indices.exists(index=index_name):
                return jsonify({'error': f'Collection {collection_name} does not exist'}), 404
            
            # Generate query embedding
            query_vector = embeddings.embed_query(question)
            
            # Search for physical feature chunks (exclude activation keywords)
            search_body = {
                "size": 20,
                "_source": ["chunk_id", "text", "metadata"],
                "query": {
                    "bool": {
                        "must": [
                            {
                                "knn": {
                                    "embedding": {
                                        "vector": query_vector,
                                        "k": 20
                                    }
                                }
                            }
                        ],
                        "should": [
                            {"match": {"text": "processor"}},
                            {"match": {"text": "memory"}},
                            {"match": {"text": "core"}},
                            {"match": {"text": "GB"}}
                        ],
                        "must_not": [
                            {"match": {"text": "activation"}},
                            {"match": {"text": "activations"}}
                        ],
                        "minimum_should_match": 1
                    }
                }
            }
            
            response = client.search(index=index_name, body=search_body)
            hits = response['hits']['hits']
            
            logger.info(f"Found {len(hits)} potential physical feature chunks")
            
            # Extract physical features from chunks
            physical_service = PhysicalFeatureService()
            chunks = [{'text': hit['_source']['text'], 'metadata': hit['_source'].get('metadata', {})}
                     for hit in hits]
            
            features = physical_service.extract_features_from_chunks(chunks)
            
            if not features:
                server_model = classification.get('server_model', 'unknown')
                answer = (
                    f"I couldn't find any physical processor or memory features in the sales manual for the IBM Power {server_model}. "
                    f"This could mean the data needs to be re-ingested or the features are documented differently."
                )
                
                return jsonify({
                    'success': True,
                    'query_type': 'physical_feature_lookup',
                    'answer': answer,
                    'features': [],
                    'results': [{
                        'content': answer,
                        'metadata': {'source': 'sales_manual', 'total_features': 0},
                        'score': 1.0
                    }],
                    'count': 0,
                    'classification': classification,
                    'physical_feature_lookup': True
                })
            
            # Generate answer
            answer = physical_service.generate_physical_feature_answer(features, question)
            
            # Extract source URL
            source_url = None
            source_filename = None
            for hit in hits:
                metadata = hit['_source'].get('metadata', {})
                if metadata.get('source'):
                    source_url = metadata['source']
                    source_filename = metadata.get('filename') or metadata.get('source_filename')
                    break
            
            result_metadata = {
                'source': 'sales_manual',
                'total_features': len(features),
                'available_features': len([f for f in features if f.is_available]),
                'discontinued_features': len([f for f in features if not f.is_available])
            }
            
            if source_url:
                result_metadata['source_url'] = source_url
            if source_filename:
                result_metadata['source_filename'] = source_filename
            
            return jsonify({
                'success': True,
                'query_type': 'physical_feature_lookup',
                'answer': answer,
                'features': [f.to_dict() for f in features],
                'results': [{
                    'content': answer,
                    'metadata': result_metadata,
                    'score': 1.0
                }],
                'count': len(features),
                'classification': classification,
                'physical_feature_lookup': True
            })
        
        elif classification['query_type'] == 'metadata_lookup':
            # Metadata-based search (e.g., feature codes, withdrawal dates)
            # Use OpenSearch metadata filters
            client = get_opensearch_client()
            index_name = _generate_index_name(collection_name)
            
            if not client.indices.exists(index=index_name):
                return jsonify({'error': f'Collection {collection_name} does not exist'}), 404
            
            # Build metadata query
            must_clauses = [{"match": {"text": question}}]
            
            # Add entity filters if available
            if classification.get('server_model'):
                must_clauses.append({
                    "match": {"metadata.server_model": classification['server_model']}
                })
            
            if classification.get('feature_code'):
                must_clauses.append({
                    "match": {"metadata.feature_codes": classification['feature_code']}
                })
            
            search_body = {
                "size": k * 2,  # Get more for reranking
                "_source": ["chunk_id", "text", "metadata"],
                "query": {
                    "bool": {
                        "must": must_clauses
                    }
                }
            }
            
            response = client.search(index=index_name, body=search_body)
            hits = response['hits']['hits']
            
            logger.info(f"Metadata search found {len(hits)} results")
            
        else:  # QueryType.RAG - Standard RAG with vector search
            # Get embeddings and client
            embeddings = get_embeddings()
            client = get_opensearch_client()
            index_name = _generate_index_name(collection_name)
            
            if not client.indices.exists(index=index_name):
                return jsonify({'error': f'Collection {collection_name} does not exist'}), 404
            
            # Generate query embedding
            query_vector = embeddings.embed_query(question)
            
            # Retrieve more candidates for reranking
            retrieval_k = k * 4 if use_reranking else k
            
            # Build search query based on mode
            if mode == "dense":
                search_body = {
                    "size": retrieval_k,
                    "_source": ["chunk_id", "text", "metadata"],
                    "query": {
                        "knn": {
                            "embedding": {
                                "vector": query_vector,
                                "k": retrieval_k
                            }
                        }
                    }
                }
            elif mode == "sparse":
                search_body = {
                    "size": retrieval_k,
                    "_source": ["chunk_id", "text", "metadata"],
                    "query": {
                        "match": {"text": question}
                    }
                }
            else:  # hybrid
                search_body = {
                    "size": retrieval_k,
                    "_source": ["chunk_id", "text", "metadata"],
                    "query": {
                        "hybrid": {
                            "queries": [
                                {
                                    "knn": {
                                        "embedding": {
                                            "vector": query_vector,
                                            "k": retrieval_k
                                        }
                                    }
                                },
                                {
                                    "match": {"text": question}
                                }
                            ]
                        }
                    }
                }
            
            # Execute search with fallback to dense if hybrid fails
            try:
                params = {"search_pipeline": "hybrid_pipeline"} if mode == "hybrid" else {}
                response = client.search(index=index_name, body=search_body, params=params)
                hits = response['hits']['hits']
                logger.info(f"{mode.upper()} search found {len(hits)} results")
            except Exception as search_error:
                if mode == "hybrid":
                    # Hybrid search failed, fall back to dense search
                    logger.warning(f"Hybrid search failed: {search_error}. Falling back to dense search.")
                    search_body = {
                        "size": retrieval_k,
                        "_source": ["chunk_id", "text", "metadata"],
                        "query": {
                            "knn": {
                                "embedding": {
                                    "vector": query_vector,
                                    "k": retrieval_k
                                }
                            }
                        }
                    }
                    response = client.search(index=index_name, body=search_body)
                    hits = response['hits']['hits']
                    logger.info(f"Dense fallback search found {len(hits)} results")
                else:
                    # Re-raise if not hybrid mode
                    raise
        
        # Step 3: Apply reranking if enabled and we have RAG/metadata results
        if use_reranking and classification['query_type'] != 'table_lookup' and len(hits) > 0:
            reranker = get_reranker_service()
            
            # Prepare chunks for reranking (reranker expects list of dicts with 'text' field)
            chunks = [{"text": hit["_source"].get("text", ""), "hit": hit} for hit in hits]
            
            # Rerank - returns reranked chunks
            reranked_chunks = reranker.rerank(question, chunks, top_k=k)
            
            # Extract the original hits from reranked chunks
            reranked_hits = [chunk["hit"] for chunk in reranked_chunks]
            
            logger.info(f"Reranked to top {len(reranked_hits)} results")
        else:
            # No reranking - just take top k
            reranked_hits = hits[:k]
        
        # Step 4: Format results
        formatted_results = []
        for i, hit in enumerate(reranked_hits):
            source = hit["_source"]
            result = {
                'content': source.get("text"),
                'metadata': source.get("metadata", {}),
                'score': float(hit.get("_score", 0)),
                'rank': i + 1,
                'reranked': use_reranking and classification['query_type'] != 'table_lookup'
            }
            formatted_results.append(result)
        
        return jsonify({
            'success': True,
            'query_type': classification['query_type'],
            'results': formatted_results,
            'count': len(formatted_results),
            'classification': classification,
            'reranking_applied': use_reranking and classification['query_type'] != 'table_lookup'
        })
        
    except Exception as e:
        logger.error(f"Error searching: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({'error': str(e)}), 500

# ============================================================================
# SCRAPED CONTENT INGESTION ENDPOINT
# ============================================================================

def _index_chunks(collection_name, chunks, url, replace=False):
    """Embed and bulk-index pre-computed chunks into the collection's index.

    replace=True deletes the index first (chunk ids are positional, so a re-chunked family would leave
    stale chunks behind). Returns (indexed_count, failed_count, chunk_types).
    """
    from opensearchpy.helpers import bulk
    chunk_types = {}
    for chunk in chunks:
        chunk_type = chunk.get('metadata', {}).get('section_type', 'content_section')
        chunk_types[chunk_type] = chunk_types.get(chunk_type, 0) + 1
    
    client = get_opensearch_client()
    embeddings = get_embeddings()
    
    index_name = _generate_index_name(collection_name)
    dim = embeddings.client.get_sentence_embedding_dimension()
    # With replace, chunks go into a new index and only replace the old one if all of them were indexed,
    # so a bad scrape or a mapping error can never leave the family empty.
    write_index = index_name
    if replace and client.indices.exists(index=index_name):
        write_index = f"{index_name}_new"
        if client.indices.exists(index=write_index):
            client.indices.delete(index=write_index)
    _setup_index(write_index, dim)
    
    # Batch embed and bulk index chunks (batches of 100)
    batch_size = 100
    indexed_count = 0
    failed_count = 0
    
    for batch_start in range(0, len(chunks), batch_size):
        batch = chunks[batch_start:batch_start + batch_size]
        texts = [c['text'] for c in batch]
        
        try:
            batch_embeddings = embeddings.embed_documents(texts)
        except Exception as e:
            logger.warning(f"Batch embedding failed ({e}), falling back to embed_query per chunk")
            batch_embeddings = [embeddings.embed_query(t) for t in texts]
            
        actions = []
        for i, chunk in enumerate(batch):
            global_idx = batch_start + i
            meta = chunk.get('metadata', {})
            source_val = meta.get('source', url)
            sec_title = meta.get('section_title', '')
            doc_id = hashlib.md5(f"{source_val}_{sec_title}_{global_idx}".encode()).hexdigest()
            
            actions.append({
                "_index": write_index,
                "_id": doc_id,
                "_source": {
                    "text": chunk["text"],
                    "embedding": batch_embeddings[i],
                    "metadata": meta
                }
            })
            
        try:
            success_n, errors = bulk(client, actions, refresh=False, stats_only=True)
            indexed_count += success_n
            failed_count += len(actions) - success_n
        except Exception as e:
            logger.error(f"Bulk index error on batch {batch_start}: {e}")
            failed_count += len(actions)
            
    client.indices.refresh(index=write_index)
    if write_index != index_name:
        if failed_count or not indexed_count:
            client.indices.delete(index=write_index)
            logger.error(f"Replace of {index_name} abandoned ({indexed_count} indexed, {failed_count} failed); old index kept")
        else:
            # Announcement-letter chunks (doc_type=announcement) live in the family index next to the Sales Manual
            # but are not part of it: carry them into the new index, or every manual refresh would delete them.
            try:
                kept = client.reindex(
                    body={"source": {"index": index_name,
                                     "query": {"term": {"metadata.doc_type.keyword": "announcement"}}},
                          "dest": {"index": write_index}},
                    wait_for_completion=True, refresh=True, request_timeout=600)
                logger.info(f"Carried {kept.get('created', 0)} announcement chunks into the new {index_name}")
            except Exception as e:
                client.indices.delete(index=write_index)
                logger.error(f"Replace of {index_name} abandoned: could not carry announcement chunks over: {e}")
                raise
            client.indices.delete(index=index_name)  # chunk ids are positional: nothing of the old version may stay
            _setup_index(index_name, dim)
            client.reindex(body={"source": {"index": write_index}, "dest": {"index": index_name}},
                           wait_for_completion=True, refresh=True, request_timeout=600)
            client.indices.delete(index=write_index)
            logger.info(f"Replaced index {index_name} with {indexed_count} chunks")
    logger.info(f"Ingestion complete for {collection_name}: {indexed_count} indexed, {failed_count} failed")
    return indexed_count, failed_count, chunk_types


@app.route('/api/ingest-chunks', methods=['POST'])
@app.route('/ingest-chunks', methods=['POST'])
def ingest_chunks():
    """
    Ingest pre-computed chunks (from chunk_tree.py / local corpus) directly into OpenSearch.
    Accepts: {
        'collection_name': '...', # optional, defaults to family-based or mtm-based
        'family': '9080-03',
        'mtms': ['9080-M9S'],
        'server_name': 'IBM Power System E980',
        'url': '...',
        'published': '...',
        'chunks': [ { 'text': '...', 'metadata': { ... } } ]
    }
    """
    try:
        from opensearchpy.helpers import bulk
        data = request.get_json()
        if not data or 'chunks' not in data:
            return jsonify({'error': 'Invalid request: chunks list required'}), 400
        
        chunks = data.get('chunks', [])
        if not chunks:
            return jsonify({'error': 'No chunks provided'}), 400
            
        family = data.get('family')
        mtms = data.get('mtms', [])
        mtm = data.get('mtm') or (mtms[0] if mtms else None)
        server_name = data.get('server_name', 'Untitled')
        url = data.get('url', 'unknown')
        collection_name = data.get('collection_name')
        
        if not collection_name:
            if family:
                collection_name = f"{OPENSEARCH_DB_PREFIX}_family_{family.lower().replace('-', '_')}"
            elif mtm:
                collection_name = f"{OPENSEARCH_DB_PREFIX}_mtm_{mtm.lower().replace('-', '_')}"
            else:
                collection_name = f"{OPENSEARCH_DB_PREFIX}_ibm_docs"
                
        logger.info(f"Ingesting {len(chunks)} pre-computed chunks into collection: {collection_name} (family: {family}, mtms: {mtms})")
        
        indexed_count, failed_count, chunk_types = _index_chunks(
            collection_name, chunks, url, replace=bool(data.get('replace')))
        if not indexed_count:
            return jsonify({'success': False, 'error': f'0 of {len(chunks)} chunks indexed (see backend log)',
                            'collection': collection_name, 'failed': failed_count}), 500
        
        return jsonify({
            'success': True,
            'collection': collection_name,
            'indexed': indexed_count,
            'failed': failed_count,
            'chunk_distribution': chunk_types,
            'page_title': server_name,
            'family': family,
            'mtms': mtms,
            'source_url': url
        })
    except Exception as e:
        logger.error(f"Error in ingest_chunks: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({'error': str(e)}), 500


@app.route('/ingest-scraped-content', methods=['POST'])
def ingest_scraped_content():
    """
    Ingest scraped content with smart hierarchical chunking
    Preserves table structure and creates semantic chunks for hybrid query system
    """
    try:
        from opensearchpy.helpers import bulk
        data = request.get_json()
        
        if not data or not data.get('success'):
            return jsonify({'error': 'Invalid scraped data'}), 400
        
        url = data.get('url', 'unknown')
        page_title = data.get('page_title', 'Untitled')
        full_text = data.get('full_text', '')
        html = data.get('html', '')
        sections = data.get('sections', [])
        server_model = data.get('server_model', None)
        mtm = data.get('mtm', None)
        force = data.get('force', False)
        
        if html:
            # V2 Tree-based chunker
            from ibm_docs_tree import parse_page
            from chunk_tree import chunk_page
            page = parse_page(html)
            page['url'] = url
            if server_model and not page.get('server_name_hint'):
                page['server_name_hint'] = server_model
            chunks, skipped = chunk_page(page)
            family = page.get('family')
            mtms = page.get('mtms', [])
            page_title = page.get('page_title', page_title)
            mtm = page.get('mtm', mtm)
            logger.info(f"V2 tree chunking created {len(chunks)} chunks (family={family}, mtms={mtms})")
        elif not full_text:
            return jsonify({'error': 'No content found in scraped data'}), 400
        else:
            # Fallback for legacy text payload
            from sales_manual_chunker import SalesManualChunker
            chunker = SalesManualChunker(max_chunk_size=1500, overlap=100)
            chunks = chunker.chunk_sales_manual(
                full_text=full_text,
                server_name=page_title,
                mtm=mtm or server_model or 'unknown',
                url=url,
                sections=sections
            )
            family = None
            mtms = [mtm] if mtm else []
        
        logger.info(f"Ingesting scraped content from: {url}")
        logger.info(f"Server: {page_title}, MTM: {mtm}, Chunks: {len(chunks)}")
        
        # Determine collection name
        if family:
            collection_name = f"{OPENSEARCH_DB_PREFIX}_family_{family.lower().replace('-', '_')}"
        elif mtm:
            collection_name = f"{OPENSEARCH_DB_PREFIX}_mtm_{mtm.lower().replace('-', '_')}"
        elif server_model:
            collection_name = f"{OPENSEARCH_DB_PREFIX}_power_{server_model.lower().replace('-', '_')}"
        else:
            collection_name = f"{OPENSEARCH_DB_PREFIX}_ibm_docs"
        
        logger.info(f"Smart chunking created {len(chunks)} chunks")
        
        # Log chunk distribution by type
        chunk_types = {}
        for chunk in chunks:
            chunk_type = chunk['metadata']['section_type']
            chunk_types[chunk_type] = chunk_types.get(chunk_type, 0) + 1
        
        logger.info(f"Chunk distribution: {chunk_types}")
        
        # Initialize OpenSearch and embeddings
        client = get_opensearch_client()
        embeddings = get_embeddings()
        
        # Generate index name and create if needed
        index_name = _generate_index_name(collection_name)
        _setup_index(index_name, embeddings.client.get_sentence_embedding_dimension())
        
        # Check existing content hash if not forced
        new_content_hash = chunks[0].get('metadata', {}).get('content_hash') if chunks else None
        if not force and new_content_hash and client.indices.exists(index=index_name):
            try:
                search_res = client.search(
                    index=index_name,
                    body={"size": 1, "query": {"match_all": {}}, "_source": ["metadata.content_hash", "content_hash"]}
                )
                if search_res['hits']['total']['value'] > 0:
                    src = search_res['hits']['hits'][0]['_source']
                    existing_hash = src.get('content_hash') or src.get('metadata', {}).get('content_hash')
                    if existing_hash == new_content_hash:
                        logger.info(f"Content hash {new_content_hash[:8]} matches existing index. Skipping re-ingestion.")
                        return jsonify({
                            'success': True,
                            'skipped': True,
                            'reason': 'unchanged',
                            'collection': collection_name,
                            'content_hash': new_content_hash,
                            'page_title': page_title
                        })
            except Exception as e:
                logger.warning(f"Error checking existing hash: {e}")
        
        # Batch embed and bulk index chunks (batches of 100)
        batch_size = 100
        indexed_count = 0
        failed_count = 0
        
        for batch_start in range(0, len(chunks), batch_size):
            batch = chunks[batch_start:batch_start + batch_size]
            texts = [c['text'] for c in batch]
            
            try:
                batch_embeddings = embeddings.embed_documents(texts)
            except Exception as e:
                logger.warning(f"Batch embedding failed ({e}), falling back to embed_query")
                batch_embeddings = [embeddings.embed_query(t) for t in texts]
                
            actions = []
            for i, chunk in enumerate(batch):
                global_idx = batch_start + i
                meta = chunk.get('metadata', {})
                source_val = meta.get('source', url)
                sec_title = meta.get('section_title', '')
                doc_id = hashlib.md5(f"{source_val}_{sec_title}_{global_idx}".encode()).hexdigest()
                
                actions.append({
                    "_index": index_name,
                    "_id": doc_id,
                    "_source": {
                        "text": chunk["text"],
                        "embedding": batch_embeddings[i],
                        "metadata": meta
                    }
                })
                
            try:
                success_n, errors = bulk(client, actions, refresh=False, stats_only=True)
                indexed_count += success_n
                failed_count += len(actions) - success_n
            except Exception as e:
                logger.error(f"Bulk index error on batch {batch_start}: {e}")
                failed_count += len(actions)
        
        # Refresh index
        client.indices.refresh(index=index_name)
        
        logger.info(f"Ingestion complete: {indexed_count} indexed, {failed_count} failed")
        
        return jsonify({
            'success': True,
            'collection': collection_name,
            'indexed': indexed_count,
            'failed': failed_count,
            'chunk_distribution': chunk_types,
            'page_title': page_title,
            'source_url': url,
            'family': family,
            'mtms': mtms,
            'mtm': mtm,
            'content_hash': new_content_hash
        })
        
    except Exception as e:
        logger.error(f"Error ingesting scraped content: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({'error': str(e)}), 500


# ============================================================================
# LLM GENERATION ENDPOINT
# ============================================================================

@app.route('/api/generate', methods=['POST'])
def generate():
    """
    Generate response with intelligent query routing
    - Table lookup queries: Fast response from structured data (no LLM)
    - Regular queries: Full RAG with LLM
    """
    try:
        start_time = time.time()
        data = request.get_json()
        prompt = data.get('prompt')
        temperature = data.get('temperature', 0.1)
        n_predict = data.get('n_predict', 400)
        stream = data.get('stream', False)
        model = data.get('model') or ('openai' if LLM_BASE_URL else 'granite')  # 'granite', 'tinyllama', 'vllm', 'ollama' or 'openai'
        
        # Get clarification parameters from UI
        server_mtm_override = data.get('server_mtm')  # MTM selected by user (e.g., "9009-42A")
        server_model_override = data.get('server_model')  # Server model selected by user (e.g., "S924")
        lifecycle_field_override = data.get('lifecycle_field')  # Lifecycle field selected by user
        product_id_override = data.get('product_id')  # Program Number selected by user (e.g., "5765-H39")
        upgrade_kind_override = data.get('upgrade_kind')  # 'physical' / 'activation' / 'adapters' selected by user
        
        if not prompt:
            return jsonify({'error': 'prompt is required'}), 400
        
        logger.info(f"Processing query: {prompt[:100]}...")
        if server_mtm_override:
            logger.info(f"User selected MTM: {server_mtm_override}")
        if server_model_override:
            logger.info(f"User selected server model: {server_model_override}")
        if lifecycle_field_override:
            logger.info(f"User selected lifecycle field: {lifecycle_field_override}")
        
        # Choices the user has already made. Clarification responses hand them back so the UI
        # can re-send them with the next choice (it re-sends the original question each time).
        resolved = {k: v for k, v in (('server_mtm', server_mtm_override),
                                      ('server_model', server_model_override),
                                      ('lifecycle_field', lifecycle_field_override),
                                      ('product_id', product_id_override),
                                      ('upgrade_kind', upgrade_kind_override),
                                      ('cores', data.get('cores')),
                                      ('perf_metric', data.get('perf_metric')),
                                      ('old_server', data.get('old_server')),
                                      ('new_server', data.get('new_server')),
                                      ('target_gen', data.get('target_gen')),
                                      ('headroom_pct', data.get('headroom_pct'))) if v is not None}

        # ------------------------------------------------------------------ RPQ (Request for Price Quotation)
        # RPQs are IBM announcement letters, not Sales Manual content, and are not ingested: the answer is the top
        # of IBM Documentation's own announcement search (via the scraper). No LLM. See rpq_service.py.
        if rpq_service.is_rpq_query(prompt):
            answer_stream.progress('Searching IBM Documentation for RPQs')
            rpq_res = rpq_service.handle_query(prompt, data)
            logger.info(f"Handled by rpq_service: {rpq_res.get('processing_method')} ({rpq_res.get('rpq_count')} RPQs)")
            rpq_res['response_time_ms'] = int((time.time() - start_time) * 1000)
            rpq_res['resolved'] = resolved
            return jsonify(rpq_res)

        # ------------------------------------------------------------------ Power performance (rPerf / CPW / sizing)
        # Deterministic performance lookups, comparisons, and sizing from IBM consolidated workbook.
        # Handled BEFORE Intent LLM and software lookup so performance queries answer in ~1ms without LLM latency.
        if power_performance_service.is_performance_query(prompt) or data.get('perf_metric') or data.get('cores'):
            perf_res = power_performance_service.handle_query(prompt, data)
            if perf_res:
                logger.info(f"Handled by power_performance_service: query_type={perf_res.get('query_type')}")
                perf_res['response_time_ms'] = int((time.time() - start_time) * 1000)
                perf_res['resolved'] = resolved
                return jsonify(perf_res)

        # Step 1: Classify the query to determine if it's a table lookup
        answer_stream.progress('Understanding your question')
        classifier = get_query_classifier()
        query_intent = classifier.get_query_intent(prompt)
        query_type = query_intent['query_type']
        
        # Override query intent with user selections if provided
        if server_mtm_override:
            # Convert MTM to server model (e.g., "9009-42A" -> "S924")
            from server_mtm_mapper import MTM_SERVER_MAP
            server_model = MTM_SERVER_MAP.get(server_mtm_override)
            if server_model:
                query_intent['server_model'] = server_model
                query_intent['mtm'] = server_mtm_override
                query_intent['mtm_options'] = []  # Clear options since user already selected
                logger.info(f"Overriding with user-selected MTM: {server_mtm_override} -> {server_model}")
        
        if server_model_override:
            query_intent['server_model'] = server_model_override
            query_intent['mtm_options'] = []  # picked from the server list, which shows each MTM
            logger.info(f"Overriding with user-selected server model: {server_model_override}")
        
        if lifecycle_field_override:
            query_intent['lifecycle_field'] = lifecycle_field_override
            logger.info(f"Overriding with user-selected lifecycle field: {lifecycle_field_override}")
        
        if upgrade_kind_override in classifier.UPGRADE_KIND_ROUTES:
            query_intent['upgrade_kind'] = upgrade_kind_override
            query_type = query_intent['query_type'] = classifier.UPGRADE_KIND_ROUTES[upgrade_kind_override]
            logger.info(f"Overriding with user-selected upgrade kind: {upgrade_kind_override} -> {query_type}")
        
        logger.info(f"Query classified as: {query_type}")

        # ------------------------------------------------------------------ Software product lookup
        # When the user (or the auto-detector) identifies a software product, search
        # the rag_software_<pid> collection via full RAG rather than the hardware path.
        # This runs BEFORE the hardware MTM-clarification block so a "PowerHA" query never
        # gets routed to the hardware server list.
        active_pid = product_id_override
        if not active_pid:
            # Explicit PID typed by the user (e.g. "5765-H39")?
            explicit_pids = find_pids_in_query(prompt)
            if len(explicit_pids) == 1:
                active_pid = explicit_pids[0]
            elif is_software_query(prompt):
                # Name-based search
                matches = search_by_name(prompt)
                if len(matches) == 1:
                    active_pid = matches[0][0]
                elif len(matches) > 1:
                    # A concept question that merely names a product ("what makes AIX secure?") is answered from the
                    # learning notes when they match strongly; lifecycle and licence questions need the product.
                    if not (is_software_lifecycle_query(prompt) or is_licence_move_query(prompt)):
                        learned = _learning_response(prompt, query_intent, start_time, min_score=LEARNING_PICKER_MIN_SCORE)
                        if learned:
                            return learned
                    # Too many matches — ask the user to pick
                    # Limit to 10 options to keep the UI tidy
                    options = matches[:10]
                    logger.info(f"Software PID clarification needed: {len(options)} candidates for: {prompt[:60]}")
                    return jsonify({
                        'success': True,
                        'content': 'I found several IBM software products that could match your question. Which one are you asking about?',
                        'query_type': 'pid_clarification_needed',
                        'clarification_options': [
                            {'label': display, 'value': pid}
                            for pid, display in options
                        ],
                        'resolved': resolved,
                        'ai_services_used': ['software_product_lookup'],
                        'processing_method': 'software_name_search',
                    })
                # else matches == 0: fall through to normal hardware RAG

        if active_pid:
            # 0. "Can I move it to another server?" is a licence question: quote the licence's transfer clause
            #    (deterministic, no LLM). If the Program has no licence on file, fall through to the RAG path.
            if is_licence_move_query(prompt):
                lic_res = lookup_move(active_pid)
                if lic_res.get('success'):
                    logger.info(f"Software licence lookup successful for {active_pid} ({lic_res['transfer_class']})")
                    return jsonify({
                        'success': True,
                        'content': lic_res['answer'],
                        'query_type': 'licence_lookup',
                        'product_id': active_pid,
                        'product_name': lic_res.get('product_name'),
                        'licence_id': lic_res.get('licence_id'),
                        'transfer_class': lic_res.get('transfer_class'),
                        'response_time_ms': int((time.time() - start_time) * 1000),
                        'source_url': lic_res.get('source_url'),
                        'source_filename': lic_res.get('source_filename'),
                        'ai_services_used': ['software_product_lookup'],
                        'processing_method': 'software_licence_lookup',
                    })
                logger.info(f"Software licence lookup had no match for {active_pid}: {lic_res.get('error')}, falling back")

            # 1. Deterministic software lifecycle lookup (fast, exact, no LLM)
            if is_software_lifecycle_query(prompt) or lifecycle_field_override:
                sw_table_service = SoftwareLifecycleService(get_opensearch_client(), OPENSEARCH_DB_PREFIX)
                sw_res = sw_table_service.lookup(pid=active_pid, query=prompt, field=lifecycle_field_override)
                if sw_res.get('success'):
                    logger.info(f"Software lifecycle table lookup successful for {active_pid}")
                    return jsonify({
                        'success': True,
                        'content': sw_res['answer'],
                        'query_type': 'table_lookup',
                        'product_id': active_pid,
                        'product_name': sw_res.get('product_name'),
                        'field': sw_res.get('field'),
                        'version': sw_res.get('version'),
                        'response_time_ms': int((time.time() - start_time) * 1000),
                        'chunks_found': sw_res.get('chunks_found', 1),
                        'table_data': sw_res.get('table_data'),
                        'source_url': sw_res.get('source_url'),
                        'source_filename': sw_res.get('source_filename'),
                        'ai_services_used': ['software_product_lookup', 'opensearch'],
                        'processing_method': 'software_table_lookup',
                    })
                else:
                    logger.info(f"Software lifecycle table lookup had no match for {active_pid}: {sw_res.get('error')}, falling back to RAG")

            # 2. Route to the software RAG path: search rag_software_<pid> and answer with the LLM
            collection_name = sw_collection(active_pid)
            logger.info(f"Software RAG: PID={active_pid} collection={collection_name}")

            embeddings = get_embeddings()
            client = get_opensearch_client()
            index_name = _generate_index_name(collection_name)

            if not client.indices.exists(index=index_name):
                return jsonify({
                    'success': False,
                    'error': f'No data found for {active_pid}',
                    'query_type': 'software_rag',
                    'content': (f'I don\'t have any indexed content for Program Number {active_pid} yet. '
                                f'Please ensure the software manual has been ingested.'),
                }), 404

            # Hybrid search: BM25 + dense kNN, rerank, top-5
            answer_stream.progress(f'Searching the {active_pid} software manuals')
            query_vector = embeddings.embed_query(prompt)
            hybrid_body = {
                'size': 20,
                '_source': ['chunk_id', 'text', 'metadata'],
                'query': {
                    'bool': {
                        'should': [
                            {'match': {'text': {'query': prompt, 'boost': 1.0}}},
                            {'knn': {'embedding': {'vector': query_vector, 'k': 20, 'boost': 2.0}}},
                        ]
                    }
                }
            }
            try:
                raw = client.search(index=index_name, body=hybrid_body)
                hits = raw['hits']['hits']
            except Exception as e:
                logger.warning(f"Software RAG search failed for {index_name}: {e}")
                hits = []

            if not hits:
                return jsonify({
                    'success': True,
                    'content': f'I found the software product index for {active_pid} but no chunks matched your question. Try rephrasing.',
                    'query_type': 'software_rag',
                    'product_id': active_pid,
                    'chunks_found': 0,
                })

            # Rerank
            answer_stream.progress('Ranking the most relevant passages')
            reranker = get_reranker_service()
            docs = [{'text': h['_source']['text'], 'metadata': h['_source'].get('metadata', {})} for h in hits]
            reranked = reranker.rerank(prompt, docs, top_k=5)

            context_parts = []
            source_url = None
            for doc in reranked:
                context_parts.append(doc['text'])
                if not source_url:
                    source_url = doc.get('metadata', {}).get('source')

            context = '\n\n---\n\n'.join(context_parts)

            sw_prompt = (
                f"You are an expert on IBM software products. "
                f"Answer the following question using only the context provided.\n\n"
                f"Context:\n{context}\n\n"
                f"Question: {prompt}\n\n"
                f"Instructions:\n"
                f"- Answer concisely and accurately from the context, in your own words, in at most five sentences.\n"
                f"- Do not copy passages from the context word for word and do not use quotation marks.\n"
                f"- If the context contains a lifecycle date table, present it clearly.\n"
                f"- Cite the program name and Program Number in your answer.\n"
                f"- If the context does not contain the answer, say so.\n\n"
                f"Answer:"
            )

            # The LLM sometimes derails into unrelated tokens mid-answer (see answer_guard.py). Check each answer
            # against the context; retry once at temperature 0; if it still fails, show the best passage instead.
            sw_answer = None
            guard_failed = False
            for attempt in (1, 2):
                candidate = None
                try:
                    if LLM_BASE_URL:
                        llm_url = f"{LLM_BASE_URL}/v1/chat/completions"
                        llm_payload = {
                            "model": LLM_MODEL,
                            "messages": [{"role": "user", "content": sw_prompt}],
                            "temperature": temperature if attempt == 1 else 0,
                            "max_tokens": n_predict,
                            "stream": False,
                        }
                    else:
                        llm_url = f"http://{OLLAMA_HOST}:{OLLAMA_PORT}/api/chat"
                        llm_payload = {
                            "model": os.environ.get('OLLAMA_MODEL', 'granite4:latest'),
                            "messages": [{"role": "user", "content": sw_prompt}],
                            "stream": False,
                            "options": {"temperature": temperature if attempt == 1 else 0, "num_predict": n_predict},
                        }
                    llm_resp = answer_stream.post_llm(llm_url, llm_payload, 120)
                    if llm_resp.status_code == 200:
                        llm_json = llm_resp.json()
                        if LLM_BASE_URL:
                            candidate = llm_json['choices'][0]['message']['content'].strip()
                        else:
                            candidate = llm_json['message']['content'].strip()
                except Exception as sw_llm_err:
                    logger.warning(f"Software RAG LLM call failed: {sw_llm_err}")
                    break
                if not candidate:
                    break
                bad = degenerate_reason(candidate, context)
                if not bad:
                    sw_answer = candidate
                    break
                guard_failed = True
                logger.warning(f"Software RAG answer rejected (attempt {attempt}): {bad}")

            if sw_answer:
                content = sw_answer
            elif context_parts:
                note = ("The language model returned an unreliable answer, so here is the most relevant passage "
                        "from the manual instead:\n\n" if guard_failed else "")
                content = note + context_parts[0][:1500]
            else:
                content = 'No answer generated.'

            return jsonify({
                'success': True,
                'content': content,
                'query_type': 'software_rag',
                'product_id': active_pid,
                'collection': collection_name,
                'chunks_found': len(reranked),
                'source_url': source_url,
                'ai_services_used': ['opensearch', model],
                'processing_method': 'software_rag',
            })
        # ------------------------------------------------------------------ end software path

        # A model with variants (S924 = A or G, different MTM and manual): ask which one,
        # whatever the question type. The UI sends the choice back as server_mtm.
        mtm_options = query_intent.get('mtm_options', [])
        if mtm_options and query_intent.get('server_model'):
            server_model = query_intent['server_model']
            logger.info(f"MTM clarification for {server_model}: {len(mtm_options)} options")
            return jsonify({
                'success': True,
                'content': f"I found multiple variants of the IBM Power {server_model}. Which one are you interested in?",
                'query_type': 'mtm_clarification_needed',
                'server_model': server_model,
                'clarification_options': [
                    {'label': opt['label'], 'value': opt['mtm']}
                    for opt in mtm_options
                ],
                'resolved': resolved,
                'ai_services_used': [query_intent.get('source', 'intent')],
                'processing_method': 'nlp_intent_detection'
            })
        
        # Upgrade and activation questions need one server: the answer differs by model. A seller may
        # only say a generation ("Power10") or no server at all, so list the models, Hollywood name
        # first with the MTM in brackets, and let them pick. (A bare "S924" is asked A or G above.)
        if query_type in ('physical_feature_lookup', 'activation_lookup') and not query_intent.get('server_model'):
            from server_mtm_mapper import SERVER_MTM_MAP, generation_of, models_for_generation
            generation = query_intent.get('generation')
            models = models_for_generation(generation) or models_for_generation()
            if generation and generation_of(models[0]) == generation:
                scope = f"Power{generation[5:]}"
                content = f"Which {scope} model do you mean? The answer is different for each one."
            else:
                content = "Which IBM Power server do you mean? The answer is different for each one."
            logger.info(f"Server clarification for {query_type}: generation={generation}, {len(models)} models")
            return jsonify({
                'success': True,
                'content': content,
                'query_type': 'server_clarification_needed',
                'clarification_options': [
                    {'label': f'IBM Power {m} ({SERVER_MTM_MAP[m]})', 'value': m,
                     'processor': generation_of(m) or ''}
                    for m in models
                ],
                'resolved': resolved,
                'ai_services_used': [query_intent.get('source', 'intent')],
                'processing_method': 'nlp_intent_detection'
            })
        
        # "Upgrade" alone could mean new processors / memory, switching on installed capacity, or adapters.
        if query_type == 'physical_feature_lookup' and not query_intent.get('upgrade_kind'):
            server_model = query_intent['server_model']
            logger.info(f"Upgrade clarification for {server_model}")
            return jsonify({
                'success': True,
                'content': f"What do you want to upgrade on the IBM Power {server_model}?",
                'query_type': 'upgrade_clarification_needed',
                'server_model': server_model,
                'clarification_options': [
                    {'label': 'Add processors or memory (a physical upgrade)', 'value': 'physical'},
                    {'label': 'Switch on capacity that is already installed (activations)', 'value': 'activation'},
                    {'label': 'Add adapters, cards or drives (I/O)', 'value': 'adapters'}
                ],
                'resolved': resolved,
                'ai_services_used': [query_intent.get('source', 'intent')],
                'processing_method': 'nlp_intent_detection'
            })
        
        # Step 2: Handle table lookup queries without LLM
        if query_type == 'table_lookup':
            logger.info("Handling as table lookup query (no LLM needed)")
            table_service = get_table_lookup_service()
            
            server_model = query_intent.get('server_model')
            lifecycle_field = query_intent.get('lifecycle_field')
            if not server_model:
                # Watson detected lifecycle query but couldn't identify the server
                # Ask user to clarify which server they're asking about
                logger.info("Check_Date intent detected but no server model - requesting clarification")
                
                # Get list of available servers from our known MTM map
                from server_mtm_mapper import SERVER_MTM_MAP
                
                # Group by processor generation for better UX
                power11_servers = [(model, mtm) for model, mtm in SERVER_MTM_MAP.items() if model.startswith(('E11', 'S11'))]
                power10_servers = [(model, mtm) for model, mtm in SERVER_MTM_MAP.items() if model.startswith(('E10', 'S10', 'L10'))]
                power9_servers = [(model, mtm) for model, mtm in SERVER_MTM_MAP.items() if model.startswith(('E9', 'S9', 'H9', 'IC9', 'L9', 'LC9'))]
                
                clarification_options = []
                
                # Add POWER11 servers
                for model, mtm in sorted(power11_servers):
                    clarification_options.append({
                        'label': f'IBM Power {model} ({mtm})',
                        'value': model,
                        'processor': 'POWER11'
                    })
                
                # Add POWER10 servers
                for model, mtm in sorted(power10_servers):
                    clarification_options.append({
                        'label': f'IBM Power {model} ({mtm})',
                        'value': model,
                        'processor': 'POWER10'
                    })
                
                # Add POWER9 servers
                for model, mtm in sorted(power9_servers):
                    clarification_options.append({
                        'label': f'IBM Power {model} ({mtm})',
                        'value': model,
                        'processor': 'POWER9'
                    })
                
                return jsonify({
                    'success': True,
                    'content': f"I understand you're asking about a lifecycle date, but I couldn't identify which IBM Power server you're referring to. Which server are you interested in?",
                    'query_type': 'server_clarification_needed',
                    'clarification_options': clarification_options,
                    'resolved': resolved,
                    'ai_services_used': ['watsonx_assistant'],
                    'processing_method': 'nlp_intent_detection'
                })
            elif not lifecycle_field:
                # Watson detected Check_Date intent but didn't extract which date field
                # Ask user to clarify which lifecycle date they want
                logger.info(f"Check_Date intent detected for {server_model} but no specific lifecycle field - requesting clarification")
                return jsonify({
                    'success': True,
                    'content': f"I understand you want to check a lifecycle date for the IBM Power {server_model}. Which date would you like to know about?",
                    'query_type': 'lifecycle_clarification_needed',
                    'server_model': server_model,
                    'clarification_options': [
                        {'label': 'Announcement Date', 'value': 'announced'},
                        {'label': 'Availability Date', 'value': 'available'},
                        {'label': 'Marketing Withdrawal Date', 'value': 'withdrawn'},
                        {'label': 'End of Standard Support / Service Discontinuation', 'value': 'end_of_support'},
                        {'label': 'Support Level Changed Date', 'value': 'support_level_changed'},
                        {'label': 'Show All Lifecycle Dates', 'value': 'all'}
                    ],
                    'resolved': resolved,
                    'ai_services_used': ['watsonx_assistant'],
                    'processing_method': 'nlp_intent_detection'
                })
            else:
                # Get MTM for the server model if we have it
                logger.info(f"DEBUG: query_intent keys: {query_intent.keys()}")
                logger.info(f"DEBUG: query_intent['mtm'] = {query_intent.get('mtm')}")
                server_mtm = query_intent.get('mtm')
                logger.info(f"DEBUG: server_mtm after get = {server_mtm}")
                if not server_mtm and server_model:
                    from server_mtm_mapper import get_mtm_for_model
                    server_mtm = get_mtm_for_model(server_model)
                    logger.info(f"DEBUG: server_mtm after lookup = {server_mtm}")
                
                result = table_service.query(
                    query=prompt,
                    server_model=server_model,
                    lifecycle_field=lifecycle_field,
                    server_mtm=server_mtm
                )
                
                if result.get('success'):
                    logger.info(f"Table lookup successful for {server_model}")
                    return jsonify({
                        'success': True,
                        'content': result.get('answer', 'No answer found'),
                        'query_type': 'table_lookup',
                        'server_model': server_model,
                        'field': lifecycle_field,
                        'response_time_ms': result.get('response_time_ms', 10),
                        'chunks_found': result.get('chunks_found', 0),
                        'table_data': result.get('table_data'),
                        'source_url': result.get('source_url'),
                        'source_filename': result.get('source_filename'),
                        'ai_services_used': ['watsonx_assistant', 'opensearch'],
                        'processing_method': 'hybrid_table_lookup'
                    })
                else:
                    logger.warning(f"Table lookup failed: {result.get('error')}")
                    # Fall through to LLM if table lookup fails
        
        # Step 2.5: Handle activation feature queries
        elif query_type == 'activation_lookup':
            logger.info("Handling as activation feature query")
            
            # Get server model from query intent
            server_model = query_intent.get('server_model')
            
            if not server_model:
                return jsonify({
                    'success': False,
                    'error': 'Could not identify server model in query',
                    'query_type': 'activation_lookup',
                    'content': 'I understand you\'re asking about activation features, but I couldn\'t identify which IBM Power server you\'re referring to. Please specify the server model (e.g., E1080, S1024).'
                }), 400
            
            # Determine collection name from server model
            from server_mtm_mapper import get_mtm_for_model, get_collection_name_for_mtm
            server_mtm = get_mtm_for_model(server_model)
            
            if server_mtm:
                collection_name = get_collection_name_for_mtm(server_mtm)
            else:
                collection_name = f"{OPENSEARCH_DB_PREFIX}_power_{server_model.lower()}"
            
            logger.info(f"Looking for activation features in collection: {collection_name}")
            
            # Use vector search to find activation-related chunks
            embeddings = get_embeddings()
            client = get_opensearch_client()
            index_name = _generate_index_name(collection_name)
            
            if not client.indices.exists(index=index_name):
                return jsonify({
                    'success': False,
                    'error': f'No sales manual data found for {server_model}',
                    'query_type': 'activation_lookup',
                    'content': f'I don\'t have sales manual data for the IBM Power {server_model} yet. Please ensure the sales manual has been ingested.'
                }), 404
            
            # Generate query embedding
            query_vector = embeddings.embed_query(prompt)
            
            # Search for activation-related chunks
            # CRITICAL: Filter by section_type=feature_code to get structured feature descriptions
            # This avoids pulling from summary tables in "Highlights" or "Models" sections
            search_body = {
                "size": 100,  # Increased to get all activation features
                "_source": ["chunk_id", "text", "metadata"],
                "query": {
                    "bool": {
                        "must": [
                            # MUST be a feature_code section (from Feature Descriptions)
                            {"term": {"metadata.section_type": "feature_code"}}
                        ],
                        "should": [
                            {"match": {"text": "activation"}},
                            {"match": {"text": "activations"}},
                            {"match": {"text": "memory activation"}},
                            {"match": {"text": "processor activation"}},
                            {"match": {"text": "proc act"}},
                            {"match": {"text": "mem act"}}
                        ],
                        "minimum_should_match": 1
                    }
                },
                "sort": [
                    {"_score": {"order": "desc"}}
                ]
            }
            
            response = client.search(index=index_name, body=search_body)
            hits = response['hits']['hits']
            
            logger.info(f"Found {len(hits)} potential activation chunks")
            
            # Get processor and memory feature code lists from "Features - Chargeable" section
            # These lists help us accurately categorize activation features
            category_lists_query = {
                "size": 10,
                "_source": ["text"],
                "query": {
                    "bool": {
                        "must": [
                            {"term": {"metadata.section_type": "content_section"}},
                            {"match": {"metadata.section_title": "Features - Chargeable"}}
                        ],
                        "should": [
                            {"match": {"text": "Memory"}},
                            {"match": {"text": "Processor"}}
                        ],
                        "minimum_should_match": 1
                    }
                }
            }
            
            category_response = client.search(index=index_name, body=category_lists_query)
            category_hits = category_response['hits']['hits']
            
            # Extract feature codes from the lists
            processor_codes = set()
            memory_codes = set()
            
            for hit in category_hits:
                text = hit['_source']['text']
                # Find all feature codes in format (#CODE)
                codes = re.findall(r'\(#([A-Z0-9]{4})\)', text)
                
                # Determine if this is a processor or memory list
                text_lower = text.lower()
                if 'processor' in text_lower[:200]:  # Check first 200 chars for section header
                    processor_codes.update(codes)
                    logger.info(f"Found {len(codes)} processor codes in category list")
                elif 'memory' in text_lower[:200]:
                    memory_codes.update(codes)
                    logger.info(f"Found {len(codes)} memory codes in category list")
            
            logger.info(f"Category lists: {len(processor_codes)} processor codes, {len(memory_codes)} memory codes")
            
            # Extract activation features from chunks (no LLM for speed)
            activation_service = ActivationFeatureService(use_llm_descriptions=False, max_llm_calls=0)
            activation_service.processor_codes = processor_codes
            activation_service.memory_codes = memory_codes
            
            chunks = [{'text': hit['_source']['text'], 'metadata': hit['_source'].get('metadata', {})}
                     for hit in hits]
            
            features = activation_service.extract_features_from_chunks(chunks)
            
            if not features:
                # Provide context-aware response based on server type
                # Smaller systems (S/L series without E prefix) typically don't have activations
                is_small_system = server_model and (
                    server_model.startswith('S10') or
                    server_model.startswith('L10') or
                    server_model.startswith('S9') and len(server_model) == 4  # S922, S924, etc.
                )
                
                if is_small_system:
                    content = (
                        f"The IBM Power {server_model} is a scale-out system with fixed processor and memory configurations. "
                        f"These systems typically do not offer processor or memory activation features. "
                        f"All processors and memory are included in the base configuration."
                    )
                else:
                    content = (
                        f"I couldn't find any activation features in the sales manual for the IBM Power {server_model}. "
                        f"This could mean:\n"
                        f"• This model doesn't support processor/memory activations\n"
                        f"• The sales manual data needs to be re-ingested\n"
                        f"• The activation features are documented in a different section"
                    )
                
                return jsonify({
                    'success': True,  # Changed to True since this is valid information
                    'query_type': 'activation_lookup',
                    'content': content,
                    'server_model': server_model,
                    'features': [],
                    'summary': {
                        'total': 0,
                        'available': 0,
                        'discontinued': 0
                    },
                    'chunks_searched': len(hits),
                    'ai_services_used': ['watsonx_assistant', 'opensearch', 'activation_extractor'],
                    'processing_method': 'activation_feature_extraction'
                })
            
            # Generate natural language answer
            answer = activation_service.generate_activation_answer(features, prompt)
            summary = activation_service.format_activation_summary(features, prompt)
            
            # Extract source URL from chunk metadata (if available)
            source_url = None
            source_filename = None
            for hit in hits:
                metadata = hit['_source'].get('metadata', {})
                if metadata.get('source'):
                    source_url = metadata['source']
                    source_filename = metadata.get('filename') or metadata.get('source_filename')
                    break  # Use first available source
            
            # Build response with source information
            response_data = {
                'success': True,
                'content': answer,
                'query_type': 'activation_lookup',
                'server_model': server_model,
                'features': summary['features'],
                'categories': summary['categories'],
                'summary': summary['summary'],
                'chunks_found': len(hits),
                'ai_services_used': ['watsonx_assistant', 'opensearch', 'activation_extractor'],
                'processing_method': 'activation_feature_extraction'
            }
            
            # Add source information if available
            if source_url:
                response_data['source_url'] = source_url
                logger.info(f"Including source URL in activation response: {source_url}")
            if source_filename:
                response_data['source_filename'] = source_filename
            
            return jsonify(response_data)
        
        # Step 2.6: Handle physical feature queries (processors, memory - non-activation)
        elif query_type == 'physical_feature_lookup':
            logger.info("Handling as physical feature query")
            
            # Get server model from query intent
            server_model = query_intent.get('server_model')
            
            if not server_model:
                return jsonify({
                    'success': False,
                    'error': 'Could not identify server model in query',
                    'query_type': 'physical_feature_lookup',
                    'content': 'I understand you\'re asking about physical features, but I couldn\'t identify which IBM Power server you\'re referring to. Please specify the server model.'
                }), 400
            
            # Determine collection name
            from server_mtm_mapper import get_mtm_for_model, get_collection_name_for_mtm
            server_mtm = get_mtm_for_model(server_model)
            
            if server_mtm:
                collection_name = get_collection_name_for_mtm(server_mtm)
            else:
                collection_name = f"{OPENSEARCH_DB_PREFIX}_power_{server_model.lower()}"
            
            logger.info(f"Looking for physical features in collection: {collection_name}")
            
            # Use vector search
            embeddings = get_embeddings()
            client = get_opensearch_client()
            index_name = _generate_index_name(collection_name)
            
            if not client.indices.exists(index=index_name):
                return jsonify({
                    'success': False,
                    'error': f'No sales manual data found for {server_model}',
                    'query_type': 'physical_feature_lookup',
                    'content': f'I don\'t have sales manual data for the IBM Power {server_model} yet.'
                }), 404
            
            # Generate query embedding
            query_vector = embeddings.embed_query(prompt)
            
            # Search for physical feature chunks from Feature Descriptions (section_type=feature_code).
            # Activations are NOT excluded here by word: a processor chunk itself says "activations are
            # applied per core", so that would drop the processors. The service tells them apart by the
            # description line.
            search_body = {
                "size": 1000,  # every feature chunk of the server: a cut-off list would misstate what can be ordered
                "_source": ["chunk_id", "text", "metadata"],
                "query": {
                    "bool": {
                        "must": [
                            {"term": {"metadata.section_type": "feature_code"}}
                        ],
                        "should": [
                            {"match": {"text": "processor"}},
                            {"match": {"text": "memory"}},
                            {"match": {"text": "core"}},
                            {"match": {"text": "GB"}},
                            {"match": {"text": "CDIMM"}},
                            {"match": {"text": "GHz"}}
                        ],
                        "minimum_should_match": 1
                    }
                },
                "sort": [
                    {"_score": {"order": "desc"}}
                ]
            }
            
            response = client.search(index=index_name, body=search_body)
            hits = response['hits']['hits']
            
            logger.info(f"Found {len(hits)} potential physical feature chunks")
            
            # Get processor and memory feature code lists from "Features - Chargeable" section
            category_lists_query = {
                "size": 10,
                "_source": ["text"],
                "query": {
                    "bool": {
                        "must": [
                            {"term": {"metadata.section_type": "content_section"}},
                            {"match": {"metadata.section_title": "Features - Chargeable"}}
                        ],
                        "should": [
                            {"match": {"text": "Memory"}},
                            {"match": {"text": "Processor"}}
                        ],
                        "minimum_should_match": 1
                    }
                }
            }
            
            category_response = client.search(index=index_name, body=category_lists_query)
            category_hits = category_response['hits']['hits']
            
            # Extract feature codes from the lists
            processor_codes = set()
            memory_codes = set()
            
            for hit in category_hits:
                text = hit['_source']['text']
                codes = re.findall(r'\(#([A-Z0-9]{4})\)', text)
                
                text_lower = text.lower()
                if 'processor' in text_lower[:200]:
                    processor_codes.update(codes)
                    logger.info(f"Found {len(codes)} processor codes in category list")
                elif 'memory' in text_lower[:200]:
                    memory_codes.update(codes)
                    logger.info(f"Found {len(codes)} memory codes in category list")
            
            logger.info(f"Category lists: {len(processor_codes)} processor codes, {len(memory_codes)} memory codes")
            
            # Extract physical features
            physical_service = PhysicalFeatureService()
            physical_service.processor_codes = processor_codes
            physical_service.memory_codes = memory_codes
            
            chunks = [{'text': hit['_source']['text'], 'metadata': hit['_source'].get('metadata', {})}
                     for hit in hits]
            
            features = physical_service.extract_features_from_chunks(chunks)
            
            # Only new processors and memory; a question about one of them should not list the other
            component = physical_service.component_filter(prompt)
            wanted = (component,) if component else ('processor', 'memory')
            features = [f for f in features if f.feature_type in wanted]
            
            if not features:
                return jsonify({
                    'success': True,
                    'content': f'I couldn\'t find any physical processor or memory features in the sales manual for the IBM Power {server_model}.',
                    'query_type': 'physical_feature_lookup',
                    'server_model': server_model,
                    'features': [],
                    'chunks_found': len(hits),
                    'ai_services_used': ['watsonx_assistant', 'opensearch', 'physical_feature_extractor'],
                    'processing_method': 'physical_feature_extraction'
                })
            
            # Generate answer
            answer = physical_service.generate_physical_feature_answer(features, prompt, server_model)
            
            # Extract source URL
            source_url = None
            source_filename = None
            for hit in hits:
                metadata = hit['_source'].get('metadata', {})
                if metadata.get('source'):
                    source_url = metadata['source']
                    source_filename = metadata.get('filename') or metadata.get('source_filename')
                    break
            
            response_data = {
                'success': True,
                'content': answer,
                'query_type': 'physical_feature_lookup',
                'server_model': server_model,
                'features': [f.to_dict() for f in features],
                'chunks_found': len(hits),
                'ai_services_used': ['watsonx_assistant', 'opensearch', 'physical_feature_extractor'],
                'processing_method': 'physical_feature_extraction'
            }
            
            if source_url:
                response_data['source_url'] = source_url
                logger.info(f"Including source URL in physical feature response: {source_url}")
            if source_filename:
                response_data['source_filename'] = source_filename
            
            return jsonify(response_data)
        
        # Step 3: For general RAG queries, retrieve relevant chunks first
        logger.info(f"Using full RAG pipeline for query (type: {query_type})")
        
        # Step 3.1: Determine collection name from query intent
        server_model = query_intent.get('server_model')
        collection_name = None
        
        if server_model:
            # Get MTM for the server model
            from server_mtm_mapper import get_mtm_for_model, get_collection_name_for_mtm
            server_mtm = get_mtm_for_model(server_model)
            
            if server_mtm:
                collection_name = get_collection_name_for_mtm(server_mtm)
                logger.info(f"Using collection for {server_model} ({server_mtm}): {collection_name}")
            else:
                collection_name = f"{OPENSEARCH_DB_PREFIX}_power_{server_model.lower()}"
                logger.info(f"Using generic collection for {server_model}: {collection_name}")
        else:
            # No server identified. A broad question ("why is PowerVM different?", "what is new in Power11?") is
            # answered from the learning gems and the announcement letters; otherwise ask for a server.
            learned = _learning_response(prompt, query_intent, start_time)
            if learned:
                return learned
            # Nothing relevant to retrieve - ask user to specify
            return jsonify({
                'success': False,
                'error': 'Could not identify which server you are asking about',
                'content': 'I understand your question, but I need to know which IBM Power server you\'re asking about. Please specify the server model (e.g., E1080, S924, S1024).',
                'query_type': 'server_clarification_needed',
                'ai_services_used': ['watsonx_assistant'],
                'processing_method': 'nlp_intent_detection'
            }), 400
        
        # Step 3.2: Retrieve relevant chunks from OpenSearch
        embeddings = get_embeddings()
        client = get_opensearch_client()
        index_name = _generate_index_name(collection_name)
        
        if not client.indices.exists(index=index_name):
            return jsonify({
                'success': False,
                'error': f'No sales manual data found for {server_model}',
                'content': f'I don\'t have sales manual data for the IBM Power {server_model} yet. Please ensure the sales manual has been ingested.',
                'query_type': query_type,
                'ai_services_used': ['watsonx_assistant', 'opensearch'],
                'processing_method': 'rag_retrieval_failed'
            }), 404
        
        # ── Feature code direct lookup ───────────────────────────────────────────
        # If the query names a specific feature code (e.g. #EFP1, (#EFP1), EFP1),
        # skip semantic search entirely and hit OpenSearch with a metadata term
        # query. This is exact — "is about EFP1" not "mentions EFP1".
        # Match feature code in order of specificity:
        #   1. (#EFP1)  — parenthesised form
        #   2. #EFP1    — hash-prefixed (most common in user queries)
        #   3. "feature code EFP1" / "feature code 0010" — bare code after keyword
        # Do NOT use #?XXXX — that matches any 4-letter word like "WHAT"
        feature_code_match = (
            re.search(r'\(#([A-Z0-9]{4})\)', prompt, re.IGNORECASE) or
            re.search(r'#([A-Z0-9]{4})\b', prompt, re.IGNORECASE) or
            re.search(r'(?:feature\s+code\s+)([A-Z0-9]{4})\b', prompt, re.IGNORECASE)
        )
        # Only treat as a feature code lookup if the query looks like one
        feature_code_query_patterns = [
            r'\bfeature\s+code\b', r'#[A-Z0-9]{4}\b', r'\(#[A-Z0-9]{4}\)',
        ]
        is_feature_code_query = feature_code_match and any(
            re.search(p, prompt, re.IGNORECASE) for p in feature_code_query_patterns
        )
        if is_feature_code_query:
            feature_code = feature_code_match.group(1).upper()
            logger.info(f"Feature code direct lookup: {feature_code} in {index_name}")
            fc_response = client.search(
                index=index_name,
                body={
                    "size": 1,
                    "_source": ["text", "metadata"],
                    "query": {
                        "term": {"metadata.feature_code.keyword": feature_code}
                    }
                }
            )
            fc_hits = fc_response['hits']['hits']
            if fc_hits:
                fc_source = fc_hits[0]['_source']
                fc_meta = fc_source.get('metadata', {})
                raw_chunk = fc_source.get('text', '')

                # Announcement letters that name this feature code (withdrawals, enhancements). They sit in the
                # same family index (doc_type=announcement) and are newer than the Sales Manual text.
                letters = ''
                try:
                    ann_hits = client.search(index=index_name, body={
                        "size": 3, "_source": ["text", "metadata"],
                        "query": {"bool": {
                            "filter": [{"term": {"metadata.doc_type.keyword": "announcement"}}],
                            "must": [{"match": {"text": feature_code}}]}}})['hits']['hits']
                    letters = "\n\n".join(h['_source'].get('text', '') for h in ann_hits)
                except Exception as ann_err:
                    logger.warning(f"Announcement lookup failed for {feature_code}: {ann_err}")

                # Build a tight, constrained prompt — LLM must answer only from
                # the feature description (and any announcement letters). No external context.
                fc_prompt = (
                    f"You are a technical assistant for IBM Power Systems sales manuals.\n"
                    f"Answer the question using ONLY the feature description"
                    f"{' and announcement letter extracts' if letters else ''} below.\n"
                    f"Do not add any information not present in them.\n"
                    f"If the feature is withdrawn, state clearly when it was withdrawn.\n\n"
                    f"Feature description:\n{raw_chunk}\n\n"
                    + (f"Announcement letter extracts (each starts with its announcement id and date; cite them, "
                       f"and use only the table row for feature {feature_code} on the machine asked about):\n"
                       f"{letters}\n\n" if letters else "")
                    + f"Question: {prompt}\n\n"
                    f"Answer:"
                )

                # Call the LLM with the tight prompt (external OpenAI-compatible service if configured, else Ollama)
                ai_services = ['watsonx_assistant', 'opensearch']
                llm_answer = None
                try:
                    if LLM_BASE_URL:
                        llm_url = f"{LLM_BASE_URL}/v1/chat/completions"
                        llm_payload = {
                            "model": LLM_MODEL,
                            "messages": [{"role": "user", "content": fc_prompt}],
                            "temperature": 0.1,
                            "max_tokens": 300,
                            "stream": False
                        }
                    else:
                        llm_url = f"http://{OLLAMA_HOST}:{OLLAMA_PORT}/api/chat"
                        llm_payload = {
                            "model": os.environ.get('OLLAMA_MODEL', 'granite4:latest'),
                            "messages": [{"role": "user", "content": fc_prompt}],
                            "stream": False,
                            "options": {"temperature": 0.1, "num_predict": 300}
                        }
                    llm_resp = answer_stream.post_llm(llm_url, llm_payload, 60)
                    if llm_resp.status_code == 200:
                        llm_json = llm_resp.json()
                        if LLM_BASE_URL:
                            llm_answer = llm_json['choices'][0]['message']['content'].strip()
                        else:
                            llm_answer = llm_json['message']['content'].strip()
                        bad = degenerate_reason(llm_answer, f"{raw_chunk}\n{letters}\n{prompt}")
                        if bad:
                            logger.warning(f"Feature code LLM answer rejected: {bad} - returning raw chunk only")
                            llm_answer = None
                        else:
                            ai_services.append('llm')
                            logger.info(f"Feature code LLM answer generated for {feature_code}")
                except Exception as llm_err:
                    logger.warning(f"LLM call failed for feature code lookup: {llm_err} — returning raw chunk only")

                return jsonify({
                    'success': True,
                    'content': llm_answer or raw_chunk,   # LLM answer, or raw chunk if LLM failed
                    'raw_chunk': raw_chunk,                # Always return raw chunk for human verification
                    'query_type': 'feature_code_lookup',
                    'processing_method': 'feature_code_direct_lookup',
                    'server_model': server_model,
                    'source_url': fc_meta.get('source'),
                    'chunks_found': 1,
                    'chunks_used': [{
                        'text': raw_chunk,
                        'score': 1.0,
                        'metadata': {
                            'section': fc_meta.get('section_title', 'Feature descriptions'),
                            'section_type': fc_meta.get('section_type', 'feature_code'),
                            'feature_code': fc_meta.get('feature_code'),
                            'feature_name': fc_meta.get('feature_name', ''),
                            'is_withdrawn': fc_meta.get('is_withdrawn', False),
                            'withdrawal_date': fc_meta.get('withdrawal_date'),
                            'chunk_strategy': fc_meta.get('chunk_strategy'),
                            'chunker_version': fc_meta.get('chunker_version'),
                        }
                    }],
                    'ai_services_used': ai_services,
                })
            else:
                logger.info(f"Feature code {feature_code} not found in {index_name} — falling through to RAG")

        # Strip server/MTM tokens from the search query before hitting OpenSearch.
        # server_model and server_mtm are already resolved — they selected this
        # collection. Leaving them in the embedding/BM25 query dilutes the actual
        # topic signal (e.g. feature code #0010, memory, processor).
        # We strip the known exact values plus common surrounding phrases.
        strip_terms = []
        if server_mtm:
            strip_terms.append(re.escape(server_mtm))           # 9080-M9S
        if server_model:
            strip_terms.append(re.escape(server_model))         # E980
        # Also strip "IBM Power System", "IBM Power", "Power System" wrappers
        strip_terms += [
            r'IBM\s+Power\s+System',
            r'IBM\s+Power',
            r'Power\s+System',
        ]
        search_prompt = prompt
        for term in strip_terms:
            search_prompt = re.sub(term, '', search_prompt, flags=re.IGNORECASE)
        # Collapse multiple spaces left by stripping
        search_prompt = re.sub(r'\s{2,}', ' ', search_prompt).strip()
        logger.info(f"RAG search prompt (stripped): '{search_prompt}' (original: '{prompt[:80]}')")

        # Candidate pool: the (stripped) question plus the intent LLM's keyword rewrite, each searched
        # over all chunks and over narrative sections only; reranked below against both wordings.
        k = int(os.environ.get('RAG_TOP_K', '3'))  # Chunks kept per wording (fewer = faster LLM answer)
        search_rewrite = (query_intent.get('search_query') or '').strip()
        search_queries = [search_prompt]
        if search_rewrite and search_rewrite.lower() != search_prompt.lower():
            search_queries.append(search_rewrite)
            logger.info(f"RAG search rewrite: '{search_rewrite}'")
        # A question the classifier tied to one manual section (operating-system levels): search for
        # the section by name too, and keep its chunks whatever the reranker thinks of them.
        section_hint = query_intent.get('section_hint')
        if section_hint:
            search_queries.append(' '.join(['Technical description', section_hint['section']] + section_hint['terms']))
            logger.info(f"RAG section hint: {section_hint}")
        answer_stream.progress(f'Searching the IBM Power {server_model} Sales Manual')
        scope = query_intent.get('retrieval_scope', 'mixed')
        pool_k, content_k = _scope_pool_sizes(scope, int(os.environ.get('RAG_POOL_K', '30')),
                                              int(os.environ.get('RAG_CONTENT_K', '20')))
        hits = _rag_candidates(client, index_name, embeddings, search_queries, pool_k, content_k)
        logger.info(f"RAG candidate pool: {len(hits)} chunks from {len(search_queries)} query(ies), "
                    f"scope={scope} (all={pool_k}, narrative={content_k})")
        if not hits:
            # The hybrid candidate searches returned nothing or failed (e.g. no hybrid pipeline):
            # dense kNN search as a last resort
            logger.warning("No hybrid candidates; falling back to dense search")
            search_body = {
                "size": k * 2,
                "_source": ["chunk_id", "text", "metadata"],
                "query": {
                    "knn": {
                        "embedding": {
                            "vector": embeddings.embed_query(search_prompt),
                            "k": k * 2
                        }
                    }
                }
            }
            response = client.search(index=index_name, body=search_body)
            hits = response['hits']['hits']
            logger.info(f"Dense fallback search found {len(hits)} chunks")
        
        level_facts, level_heading = [], ""
        # Apply reranking if we have chunks: top-k for the question as asked, plus top-k for the
        # keyword rewrite (when there is one), merged. Each wording finds chunks the other misses.
        if len(hits) > 0:
            answer_stream.progress('Ranking the most relevant passages')
            reranker = get_reranker_service()
            chunks = [{"text": hit["_source"].get("text", ""), "hit": hit} for hit in hits]
            rerank_queries = [prompt] + ([search_rewrite] if len(search_queries) > 1 else [])
            reranked_hits = []
            for rerank_query in rerank_queries:
                for chunk in reranker.rerank(rerank_query, chunks, top_k=k):
                    if all(chunk["hit"]["_id"] != kept["_id"] for kept in reranked_hits):
                        reranked_hits.append(chunk["hit"])
            if search_rewrite:
                for hit in _title_matches(hits, search_rewrite):
                    if all(hit["_id"] != kept["_id"] for kept in reranked_hits):
                        reranked_hits.append(hit)
                        logger.info(f"Added heading match: {hit['_source']['text'].split(chr(10), 1)[0][:80]}")
            if section_hint:
                section_hits = _section_chunks(hits, section_hint['section'], section_hint['terms'])
                if section_hits:
                    level_texts = [h['_source'].get('text', '') for h in section_hits]
                    if MINIMUM_WORDS.search(prompt):
                        level_facts = oldest_levels(level_texts, section_hint['terms'])
                        level_heading = "Oldest level in each list above, worked out from the lists"
                    else:
                        level_facts = supported_releases(level_texts, section_hint['terms'])
                        level_heading = "Lowest listed level for each supported release in each list above (newest first), worked out from the lists"
                    logger.info(f"Software levels computed: {level_facts}")
                if section_hits:
                    # The section answers this question; feature chunks that merely mention AIX/Linux only dilute it
                    reranked_hits = section_hits + [h for h in reranked_hits
                                                    if h["_id"] not in {s["_id"] for s in section_hits}
                                                    and h["_source"].get("metadata", {}).get("section_type") != "feature_code"]
                    logger.info(f"Section '{section_hint['section']}': {len(section_hits)} chunk(s) put first")
            logger.info(f"Reranked to {len(reranked_hits)} chunks ({len(rerank_queries)} wording(s))")
        else:
            reranked_hits = []
            logger.warning("No chunks found for RAG query")
        
        # Extract source information from chunks
        source_url = None
        source_filename = None
        chunks_used = []
        
        for hit in reranked_hits:
            source = hit["_source"]
            metadata = source.get("metadata", {})
            
            # Get source URL from first chunk
            if not source_url and metadata.get('source'):
                source_url = metadata['source']
                source_filename = metadata.get('filename') or metadata.get('source_filename')
            
            # Collect chunk information for transparency — include key feature metadata
            chunk_meta = {
                'section': metadata.get('section_title', 'Unknown'),
                'section_type': metadata.get('section_type', 'Unknown'),
                'chunk_strategy': metadata.get('chunk_strategy', 'Unknown'),
                'chunker_version': metadata.get('chunker_version', 'Unknown'),
            }
            # Add feature-code specific fields when present
            if metadata.get('feature_code'):
                chunk_meta['feature_code'] = metadata['feature_code']
                chunk_meta['feature_name'] = metadata.get('feature_name', '')
                chunk_meta['is_withdrawn'] = metadata.get('is_withdrawn', False)
                chunk_meta['withdrawal_date'] = metadata.get('withdrawal_date')
                chunk_meta['csu'] = metadata.get('csu')
                chunk_meta['minimum_required'] = metadata.get('minimum_required')
                chunk_meta['maximum_allowed'] = metadata.get('maximum_allowed')
            chunks_used.append({
                'text': source.get("text", "")[:500] + "..." if len(source.get("text", "")) > 500 else source.get("text", ""),
                'score': float(hit.get("_score", 0)),
                'metadata': chunk_meta
            })
        
        # Step 3.3: Build RAG prompt with context
        if not reranked_hits:
            # No relevant chunks found
            return jsonify({
                'success': True,
                'content': f'I couldn\'t find relevant information in the sales manual for the IBM Power {server_model} to answer your question. The sales manual may not contain this information, or it may need to be re-ingested.',
                'query_type': query_type,
                'server_model': server_model,
                'chunks_found': 0,
                'chunks_used': [],
                'ai_services_used': ['watsonx_assistant', 'opensearch'],
                'processing_method': 'rag_no_chunks_found'
            })
        
        # Build context from retrieved chunks
        context_parts = []
        for i, hit in enumerate(reranked_hits, 1):
            chunk_text = hit["_source"].get("text", "")
            context_parts.append(f"[Context {i}]\n{chunk_text}\n")
        
        context = "\n".join(context_parts)
        if level_facts:
            context += (f"\n[{level_heading}]\n"
                        + "\n".join(f"- {fact}" for fact in level_facts) + "\n")
        
        # Build RAG prompt
        software_note = SOFTWARE_LEVEL_NOTE if section_hint else ""
        if level_facts:
            software_note += ("\n- The lines under [" + level_heading + "] were worked out by program from the lists and are correct. "
                              f"There are {len(level_facts)} line(s), one per list: present every one of them, keeping the list name and the order. "
                              "Do not choose between lists, do not merge them, and add only conditions shown in the context.")
        rag_prompt = f"""You are an expert on IBM Power Systems enterprise servers. You are answering questions about IBM Power servers, which are high-performance enterprise computing systems used in data centers for mission-critical workloads.

IMPORTANT CONTEXT:
- IBM Power servers (like E1080, S1024, etc.) are enterprise-grade computing systems, NOT consumer appliances
- When the sales manual mentions "heat generation" or "BTU output", this refers to the thermal characteristics of the server hardware that data center operators need to plan for cooling infrastructure
- Power consumption specifications help customers plan electrical and cooling requirements for data center deployment

Context from IBM Power Sales Manual:
{context}

Question: {prompt}

Instructions:
- Answer based ONLY on the information in the context above
- Lead with the direct answer, then add only the supporting detail the manual gives; keep it under about 150 words
- Do not add generic data center planning advice, introductions or summaries
- Write plain text with simple Markdown (short lists, **bold**). Never use LaTeX or math notation such as \\text, \\approx or [ ]; write any calculation in words, e.g. "4.6 kVA x 0.9 = about 4.1 kW"
- If the context doesn't contain enough information to fully answer the question, say so
- Do not make up information not present in the context
- Cite specific details from the context when relevant{software_note}

Answer:"""
        
        # Step 3.4: Generate response with LLM
        # Select backend by model parameter: 'granite', 'tinyllama', 'vllm', or 'ollama'
        model_lower = model.lower()
        if model_lower == 'tinyllama':
            llm_host = TINYLLAMA_HOST
            llm_port = TINYLLAMA_PORT
            llm_format = 'llamacpp'
            logger.info(f"Using TinyLlama (llama.cpp) at {llm_host}:{llm_port}")
        elif model_lower == 'openai' and LLM_BASE_URL:
            llm_host = llm_port = None
            llm_format = 'openai'
            logger.info(f"Using external OpenAI-compatible LLM at {LLM_BASE_URL} ({LLM_MODEL})")
        elif model_lower == 'vllm':
            llm_host = VLLM_HOST
            llm_port = VLLM_PORT
            llm_format = 'openai'
            logger.info(f"Using vLLM at {llm_host}:{llm_port}")
        elif model_lower == 'ollama':
            llm_host = OLLAMA_HOST
            llm_port = OLLAMA_PORT
            llm_format = 'ollama'
            logger.info(f"Using Ollama at {llm_host}:{llm_port}")
        else:
            llm_host = GRANITE_HOST
            llm_port = GRANITE_PORT
            llm_format = 'llamacpp'
            logger.info(f"Using Granite (llama.cpp) at {llm_host}:{llm_port}")

        logger.info(f"Generating RAG response with {len(reranked_hits)} chunks, format={llm_format}, temperature={temperature}, n_predict={n_predict}")

        # Build request based on API format
        if llm_format == 'ollama':
            # Ollama native API
            llm_url = f"http://{llm_host}:{llm_port}/api/chat"
            payload = {
                "model": os.environ.get('OLLAMA_MODEL', 'granite4:latest'),
                "messages": [{"role": "user", "content": rag_prompt}],
                "stream": False,
                "options": {
                    "temperature": temperature,
                    "num_predict": n_predict
                }
            }
        elif llm_format == 'openai':
            # vLLM — OpenAI-compatible chat completions
            if model_lower == 'openai':
                llm_url = f"{LLM_BASE_URL}/v1/chat/completions"
            else:
                llm_url = f"http://{llm_host}:{llm_port}/v1/chat/completions"
            payload = {
                "model": LLM_MODEL if model_lower == 'openai' else "granite",
                "messages": [{"role": "user", "content": rag_prompt}],
                "temperature": temperature,
                "max_tokens": n_predict,
                "stream": stream
            }
        else:
            # llama.cpp native completions
            llm_url = f"http://{llm_host}:{llm_port}/completion"
            payload = {
                "prompt": rag_prompt,
                "temperature": temperature,
                "n_predict": n_predict,
                "stream": stream
            }

        # Handle streaming response
        if stream:
            def generate_stream():
                try:
                    with requests.post(llm_url, json=payload, stream=True, timeout=300) as response:
                        response.raise_for_status()
                        for line in response.iter_lines():
                            if line:
                                decoded_line = line.decode('utf-8')
                                if decoded_line.startswith('data: '):
                                    yield f"{decoded_line}\n\n"
                except Exception as e:
                    logger.error(f"Streaming error: {e}")
                    yield f"data: {json.dumps({'error': str(e)})}\n\n"

            return Response(generate_stream(), mimetype='text/event-stream')

        # Non-streaming response. The model sometimes derails into unrelated tokens mid-answer (see answer_guard.py):
        # check each answer against the context, retry once at temperature 0, and if that fails too show the best
        # passage instead of the garbled text.
        def _ask_llm(temp):
            body = dict(payload)
            if llm_format == 'ollama':
                body['options'] = dict(payload['options'], temperature=temp)
            else:
                body['temperature'] = temp
            llm_response = answer_stream.post_llm(llm_url, body, 180)
            llm_response.raise_for_status()
            result = llm_response.json()
            # Extract content from whichever format was used
            if llm_format == 'ollama':
                # Ollama /api/chat returns {"message": {"role": "assistant", "content": "..."}}
                return result.get('message', {}).get('content', ''), {}
            if llm_format == 'openai':
                return result.get('choices', [{}])[0].get('message', {}).get('content', ''), {}
            # llama.cpp native
            return result.get('content', ''), result.get('timings', {})

        content, timings = _ask_llm(temperature)
        bad = degenerate_reason(content, rag_prompt)
        if bad:
            logger.warning(f"RAG answer rejected (attempt 1): {bad}")
            content, timings = _ask_llm(0)
            bad = degenerate_reason(content, rag_prompt)
            if bad:
                logger.warning(f"RAG answer rejected (attempt 2): {bad}")
                if context_parts:
                    content = ("The language model returned an unreliable answer, so here is the most relevant "
                               "passage from the manual instead:\n\n" + context_parts[0][:1500])

        # Build response with transparency
        return jsonify({
            'success': True,
            'content': content,
            'query_type': query_type,
            'server_model': server_model,
            'chunks_found': len(hits),
            'chunks_used': chunks_used,
            'source_url': source_url,
            'source_filename': source_filename,
            'model': model,
            'timings': timings,
            'llm_format': llm_format,
            'ai_services_used': ['watsonx_assistant', 'opensearch', 'reranker', 'llm'],
            'processing_method': 'full_rag_generation',
            'llm_model': model_lower
        })
        
    except requests.exceptions.Timeout:
        logger.error("LLM request timed out")
        return jsonify({'error': 'LLM request timed out'}), 504
    except requests.exceptions.RequestException as e:
        logger.error(f"Error calling LLM: {e}")
        return jsonify({'error': f'Failed to call LLM: {str(e)}'}), 500
    except Exception as e:
        logger.error(f"Error generating response: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/generate/stream', methods=['POST'])
def generate_events():
    """/api/generate as a server-sent event stream, so the UI can show progress and the answer as it is written.

    The request body is the same as for /api/generate. generate() runs unchanged in a worker thread; what it
    reports through answer_stream is sent as events, and its JSON answer is sent last:
        event: progress      data: {"text": "Searching the Sales Manual"}
        event: answer_reset  data: {}                  (a new LLM attempt starts; drop streamed text)
        event: answer_delta  data: {"text": "..."}     (next piece of the answer text)
        event: final         data: {"status": 200, "body": {...the /api/generate JSON...}}
    The final body always carries the checked answer (answer guard applied); the UI replaces any streamed text
    with it. Questions answered without the LLM send only the final event.
    """
    started = time.time()
    request_body = request.get_json(silent=True)

    def run():
        rv = generate()
        return rv if isinstance(rv, tuple) else (rv, rv.status_code)

    def on_done(status, body):
        usage_metrics.record_request(status, request_body, body, int((time.time() - started) * 1000))

    return answer_stream.stream_events(run, on_done)


# ============================================================================
# SALES MANUAL BULK INGESTION ENDPOINTS
# ============================================================================

# Global state for tracking bulk ingestion progress
bulk_ingestion_state = {
    'in_progress': False,
    'current_server': None,
    'completed': [],
    'failed': [],
    'total': 0,
    'started_at': None
}

# Lightweight IBM page used to verify Selenium is fully ready after a cold start.
# Dynamic enough to exercise Chromium but much smaller than a full Sales Manual.
SCRAPER_PROBE_URL = "https://www.ibm.com/support/pages/ibm-power-announcements"

def _wait_for_scraper_ready(scraper_url, max_attempts=3, wait_seconds=10):
    """
    Ensure the Code Engine scraper is genuinely ready — not just the container,
    but Selenium/Chromium inside it.

    Strategy:
      1. Hit /health to wake the container (fast, no Selenium involved).
      2. Probe with a lightweight known-dynamic IBM page up to max_attempts times.
         A successful scrape confirms Chromium has fully initialised.

    Returns True if ready, False if all attempts failed (caller should still
    proceed — the real scrape has its own retry logic).
    """
    import time

    # Step 1: wake the container
    try:
        requests.get(f"{scraper_url}/health", timeout=30)
        logger.info(f"[Scraper] Container is up at {scraper_url}")
    except requests.exceptions.RequestException as e:
        logger.warning(f"[Scraper] Health check failed: {e} — container may still be starting")

    # Step 2: probe until Selenium is ready
    for attempt in range(1, max_attempts + 1):
        logger.info(f"[Scraper] Selenium readiness probe attempt {attempt}/{max_attempts} "
                    f"(waiting {wait_seconds}s before probe)...")
        time.sleep(wait_seconds)
        try:
            resp = requests.get(
                f"{scraper_url}/scrape",
                params={"url": SCRAPER_PROBE_URL, "wait": 5},
                timeout=60
            )
            if resp.status_code == 200 and resp.json().get("success"):
                logger.info(f"[Scraper] ✅ Selenium ready after probe attempt {attempt}")
                return True
            logger.warning(f"[Scraper] Probe attempt {attempt} returned success=False: "
                           f"{resp.json().get('error', 'unknown')}")
        except requests.exceptions.RequestException as e:
            logger.warning(f"[Scraper] Probe attempt {attempt} failed: {e}")

    logger.warning("[Scraper] ⚠️  Scraper not confirmed ready after all probe attempts — "
                   "proceeding anyway, real scrape has its own retry logic")
    return False


@app.route('/api/ingest-sales-manual', methods=['POST'])
def ingest_sales_manual():
    """
    Trigger scraping and ingestion of a single IBM Power server Sales Manual
    Calls the Windows scraper service and ingests the results
    Uses MTM (Machine Type-Model) as the unique identifier for collections
    """
    try:
        data = request.get_json()
        mtm = data.get('mtm')  # e.g., "9080-HEU", "9009-42A"
        server_model = data.get('server_model')  # e.g., "E1180", "S924"
        server_name = data.get('server_name')  # e.g., "IBM Power E1180"
        processor = data.get('processor', 'POWER')
        sales_manual_url = data.get('url')  # Sales manual URL
        
        if not mtm:
            return jsonify({'error': 'mtm is required'}), 400
        if not sales_manual_url:
            return jsonify({'error': 'url is required'}), 400
        
        logger.info(f"Starting Sales Manual ingestion for MTM {mtm} ({server_name})")
        
        # Update bulk ingestion state
        bulk_ingestion_state['current_server'] = f"{server_model} ({mtm})"
        
        # Ensure scraper container AND Selenium are ready before the real scrape
        scraper_url = os.environ.get('SCRAPER_URL', 'http://host.docker.internal:5000')
        _wait_for_scraper_ready(scraper_url)
        
        logger.info(f"Calling scraper at {scraper_url}/scrape?url={sales_manual_url}")
        
        # Retry logic for transient failures (e.g., cold starts)
        max_retries = 3
        retry_delay = 5  # seconds
        scraper_data = None
        last_error = None
        
        for attempt in range(max_retries):
            try:
                if attempt > 0:
                    logger.info(f"Retry attempt {attempt + 1}/{max_retries} for MTM {mtm}")
                    import time
                    time.sleep(retry_delay)
                
                # Use GET request with URL parameter as the scraper expects
                scraper_response = requests.get(
                    f"{scraper_url}/scrape",
                    params={'url': sales_manual_url, 'wait': 10},
                    timeout=600  # 10 minute timeout for scraping
                )
                scraper_response.raise_for_status()
                scraper_data = scraper_response.json()
                
                if not scraper_data.get('success'):
                    error_msg = scraper_data.get('error', 'Scraping failed')
                    logger.warning(f"Scraper returned error for MTM {mtm} (attempt {attempt + 1}): {error_msg}")
                    last_error = error_msg
                    continue  # Retry
                
                # Success!
                logger.info(f"Scraping successful for MTM {mtm}, got {scraper_data.get('sections_count', 0)} sections")
                break
                
            except requests.exceptions.Timeout:
                error_msg = f"Scraper timeout for MTM {mtm} (attempt {attempt + 1})"
                logger.warning(error_msg)
                last_error = 'Timeout'
                if attempt == max_retries - 1:
                    # Final attempt failed
                    bulk_ingestion_state['failed'].append({
                        'server': mtm,
                        'error': 'Timeout after retries'
                    })
                    return jsonify({'error': error_msg}), 504
                    
            except requests.exceptions.RequestException as e:
                error_msg = f"Failed to call scraper (attempt {attempt + 1}): {str(e)}"
                logger.warning(error_msg)
                last_error = str(e)
                if attempt == max_retries - 1:
                    # Final attempt failed
                    bulk_ingestion_state['failed'].append({
                        'server': mtm,
                        'error': str(e)
                    })
                    return jsonify({'error': error_msg}), 500
        
        # Check if we got valid data after retries
        if not scraper_data or not scraper_data.get('success'):
            error_msg = f"Scraper failed for MTM {mtm} after {max_retries} attempts: {last_error}"
            logger.error(error_msg)
            bulk_ingestion_state['failed'].append({
                'server': mtm,
                'error': last_error or 'Unknown error'
            })
            return jsonify({'error': error_msg}), 500
        
        # Now ingest the scraped content
        # Collection name based on MTM: mtm_9080_heu, mtm_9009_42a, etc.
        collection_name = f"mtm_{mtm.lower().replace('-', '_')}"
        
        logger.info(f"Ingesting scraped content into collection: {collection_name}")
        
        # Transform Code Engine scraper format to expected format
        # Code Engine returns: {"full_text": "...", ...}
        # Backend expects: {"success": true, "full_text": "...", ...}
        transformed_data = {
            'success': True,
            'url': sales_manual_url,
            'page_title': f"{server_name} Sales Manual",
            'server_model': server_model,
            'mtm': mtm,
            'full_text': scraper_data.get('full_text', ''),
            'sections': scraper_data.get('sections', []),  # Pass structured sections so chunker uses headings not inline refs
            'scraped_at': datetime.now().isoformat()
        }
        
        # Call the existing ingest-scraped-content endpoint
        ingest_response = requests.post(
            'http://localhost:8080/ingest-scraped-content',
            json=transformed_data,
            timeout=900  # 15 minute timeout for ingestion (chunking + embeddings takes time)
        )
        
        if ingest_response.status_code == 200:
            ingest_data = ingest_response.json()
            logger.info(f"Successfully ingested MTM {mtm}: {ingest_data.get('indexed', 0)} documents")
            bulk_ingestion_state['completed'].append(mtm)
            
            return jsonify({
                'success': True,
                'mtm': mtm,
                'server_model': server_model,
                'collection': collection_name,
                'indexed': ingest_data.get('indexed', 0),
                'sections': scraper_data.get('sections_count', 0)
            })
        else:
            error_msg = f"Ingestion failed: {ingest_response.text}"
            logger.error(error_msg)
            bulk_ingestion_state['failed'].append({
                'server': mtm,
                'error': 'Ingestion failed'
            })
            return jsonify({'error': error_msg}), 500
            
    except Exception as e:
        logger.error(f"Error in ingest_sales_manual: {e}")
        bulk_ingestion_state['failed'].append({
            'server': mtm if 'mtm' in locals() else 'unknown',
            'error': str(e)
        })
        return jsonify({'error': str(e)}), 500
    finally:
        bulk_ingestion_state['current_server'] = None
        
        # Check if bulk ingestion is complete
        if bulk_ingestion_state['in_progress']:
            total_processed = len(bulk_ingestion_state['completed']) + len(bulk_ingestion_state.get('skipped', [])) + len(bulk_ingestion_state['failed'])
            if total_processed >= bulk_ingestion_state['total']:
                bulk_ingestion_state['in_progress'] = False
                logger.info(f"Bulk ingestion complete: {len(bulk_ingestion_state['completed'])} succeeded, {len(bulk_ingestion_state.get('skipped', []))} skipped, {len(bulk_ingestion_state['failed'])} failed")


@app.route('/api/bulk-ingestion-status', methods=['GET'])
def bulk_ingestion_status():
    """
    Get the current status of bulk ingestion process
    Returns progress information for polling
    """
    try:
        status = {
            'in_progress': bulk_ingestion_state['in_progress'],
            'current_server': bulk_ingestion_state['current_server'],
            'completed': bulk_ingestion_state['completed'],
            'skipped': bulk_ingestion_state.get('skipped', []),
            'failed': bulk_ingestion_state['failed'],
            'total': bulk_ingestion_state['total'],
            'completed_count': len(bulk_ingestion_state['completed']),
            'skipped_count': len(bulk_ingestion_state.get('skipped', [])),
            'failed_count': len(bulk_ingestion_state['failed']),
            'started_at': bulk_ingestion_state['started_at'],
            'force_reingest': bulk_ingestion_state.get('force_reingest', False)
        }
        logger.info(f"[Bulk Ingestion Status] in_progress={status['in_progress']}, current={status['current_server']}, completed={status['completed_count']}, skipped={status['skipped_count']}, total={status['total']}")
        return jsonify(status)
    except Exception as e:
        logger.error(f"Error getting bulk ingestion status: {e}")
        return jsonify({'error': str(e)}), 500
@app.route('/api/init-bulk-ingestion', methods=['POST'])
def init_bulk_ingestion():
    """
    Initialize the bulk ingestion state before starting
    Called by frontend before triggering individual server ingestions
    """
    try:
        data = request.get_json()
        total = data.get('total', 0)
        
        # Reset the bulk ingestion state
        bulk_ingestion_state['in_progress'] = True
        bulk_ingestion_state['current_server'] = None
        bulk_ingestion_state['completed'] = []
        bulk_ingestion_state['failed'] = []
        bulk_ingestion_state['total'] = total
        bulk_ingestion_state['started_at'] = datetime.now().isoformat()
        
        logger.info(f"Initialized bulk ingestion for {total} servers")
        
        return jsonify({
            'success': True,
            'message': f'Bulk ingestion initialized for {total} servers'
        })
    except Exception as e:
        logger.error(f"Error initializing bulk ingestion: {e}")
        return jsonify({'error': str(e)}), 500
@app.route('/api/start-bulk-ingestion', methods=['POST'])
def start_bulk_ingestion():
    """
    Start bulk ingestion of all servers in a background thread
    Returns immediately and processes servers asynchronously
    Uses MTM (Machine Type-Model) as unique identifier
    
    Supports intelligent skip logic:
    - Checks if collection exists with documents
    - Compares content hash to detect source changes
    - Skips unchanged collections (unless force=true)
    
    Includes scraper warm-up to avoid Code Engine cold start issues
    """
    try:
        # Handle empty body gracefully (frontend sends POST with no body)
        data = request.get_json(silent=True) or {}
        force_reingest = data.get('force', False)  # Force re-ingestion of all servers
        
        # Check if bulk ingestion is already in progress
        if bulk_ingestion_state['in_progress']:
            logger.warning("[Bulk Ingestion] Already in progress, rejecting new request")
            return jsonify({
                'error': 'Bulk ingestion already in progress',
                'in_progress': True,
                'current_server': bulk_ingestion_state['current_server'],
                'completed_count': len(bulk_ingestion_state['completed']),
                'total': bulk_ingestion_state['total']
            }), 409  # Conflict
        
        # Ensure scraper container AND Selenium are ready before bulk ingestion starts
        scraper_url = os.environ.get('SCRAPER_URL', 'http://host.docker.internal:5000')
        logger.info(f"[Bulk Ingestion] Waiting for scraper to be fully ready at {scraper_url}...")
        _wait_for_scraper_ready(scraper_url)
        
        # Server list with MTM and URLs - ordered by processor generation (Power11 -> Power10 -> Power9)
        # Within each generation: Enterprise first, then Scale-out, then others (largest to smallest)
        servers = [
            # POWER11
            {"mtm": "9080-HEU", "model": "E1180", "name": "IBM Power E1180", "processor": "POWER11", "url": "https://www.ibm.com/docs/en/announcements/family-908005-power-e1180-enterprise-server-9080-heu"},
            {"mtm": "9043-MRU", "model": "E1150", "name": "IBM Power E1150", "processor": "POWER11", "url": "https://www.ibm.com/docs/en/announcements/family-904302-power-e1150-enterprise-midrange-technology-based-server-9043-mru"},
            {"mtm": "9824-42A", "model": "S1124", "name": "IBM Power S1124", "processor": "POWER11", "url": "https://www.ibm.com/docs/en/announcements/family-982402-power-s1124-9824-42a"},
            {"mtm": "9824-22A", "model": "S1122", "name": "IBM Power S1122", "processor": "POWER11", "url": "https://www.ibm.com/docs/en/announcements/family-982401-power-s1122-9824-22a"},
            {"mtm": "9028-21N", "model": "S1112", "name": "IBM Power S1112", "processor": "POWER11", "url": "https://www.ibm.com/docs/en/announcements/power-s1112-server"},
            # POWER10
            {"mtm": "9080-HEX", "model": "E1080", "name": "IBM Power E1080", "processor": "POWER10", "url": "https://www.ibm.com/docs/en/announcements/power-e1080-enterprise-server"},
            {"mtm": "9043-MRX", "model": "E1050", "name": "IBM Power E1050", "processor": "POWER10", "url": "https://www.ibm.com/docs/en/announcements/power-e1050-enterprise-midrange-technology-based-server"},
            {"mtm": "9105-42A", "model": "S1024", "name": "IBM Power S1024", "processor": "POWER10", "url": "https://www.ibm.com/docs/en/announcements/power-s1024-9105-42a"},
            {"mtm": "9105-22A", "model": "S1022", "name": "IBM Power S1022", "processor": "POWER10", "url": "https://www.ibm.com/docs/en/announcements/power-s1022-9105-22a"},
            {"mtm": "9105-41B", "model": "S1014", "name": "IBM Power S1014", "processor": "POWER10", "url": "https://www.ibm.com/docs/en/announcements/power-s1014-9105-41b"},
            {"mtm": "9028-21B", "model": "S1012", "name": "IBM Power S1012", "processor": "POWER10", "url": "https://www.ibm.com/docs/en/announcements/family-9028-01-power-s1012"},
            {"mtm": "9786-42H", "model": "L1024", "name": "IBM Power L1024", "processor": "POWER10", "url": "https://www.ibm.com/docs/en/announcements/power-l1024-9786-42h"},
            {"mtm": "9786-22H", "model": "L1022", "name": "IBM Power L1022", "processor": "POWER10", "url": "https://www.ibm.com/docs/en/announcements/power-l1022-9786-22h"},
            # POWER9
            {"mtm": "9080-M9S", "model": "E980", "name": "IBM Power System E980", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-e980-9080-m9s"},
            {"mtm": "9040-MR9", "model": "E950", "name": "IBM Power System E950", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-e950-9040-mr9"},
            {"mtm": "9009-42A", "model": "S924", "name": "IBM Power System S924", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-s924-9009-42a"},
            {"mtm": "9009-42G", "model": "S924-G", "name": "IBM Power System S924", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-s924-9009-42g"},
            {"mtm": "9009-22A", "model": "S922", "name": "IBM Power System S922", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-s922-9009-22a"},
            {"mtm": "9009-22G", "model": "S922-G", "name": "IBM Power System S922", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-s922-9009-22g"},
            {"mtm": "9009-41A", "model": "S914", "name": "IBM Power System S914", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-s914-9009-41a"},
            {"mtm": "9009-41G", "model": "S914-G", "name": "IBM Power System S914", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-s914-9009-41g-2023-10-24"},
            {"mtm": "9223-42S", "model": "H924", "name": "IBM Power System H924", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-h924-9223-42s-2023-10-24"},
            {"mtm": "9223-22S", "model": "H922", "name": "IBM Power System H922", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-h922-9223-22s-2023-10-24"},
            {"mtm": "9183-22X", "model": "IC922", "name": "IBM Power System IC922", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-ic922-9183-22x-2021-12-14"},
            {"mtm": "9008-22L", "model": "L922", "name": "IBM Power System L922", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-l922-9008-22l"},
            {"mtm": "9006-22P", "model": "LC922", "name": "IBM Power System LC922", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-system-lc922-9006-22p"},
            {"mtm": "9006-12P", "model": "LC921", "name": "IBM Power System LC921", "processor": "POWER9", "url": "https://www.ibm.com/docs/en/announcements/power-systems-lc921-9006-12p"}
        ]
        
        # Initialize state
        bulk_ingestion_state['in_progress'] = True
        bulk_ingestion_state['current_server'] = None
        bulk_ingestion_state['completed'] = []
        bulk_ingestion_state['failed'] = []
        bulk_ingestion_state['skipped'] = []
        bulk_ingestion_state['total'] = len(servers)
        bulk_ingestion_state['started_at'] = datetime.now().isoformat()
        bulk_ingestion_state['force_reingest'] = force_reingest
        
        # Helper function to check if collection needs re-ingestion
        def should_reingest(server):
            """Check if server collection needs re-ingestion based on content hash"""
            mtm = server['mtm']
            logger.info(f"[Skip Check] Starting skip check for {mtm}")
            
            if force_reingest:
                logger.info(f"[Skip Check] ❌ {mtm}: Force re-ingest enabled")
                return True, "forced"
            
            try:
                # Generate collection name and use it directly as index name
                from server_mtm_mapper import get_collection_name_for_mtm
                collection_name = get_collection_name_for_mtm(mtm)
                if not collection_name:
                    logger.warning(f"[Skip Check] ❌ {mtm}: No collection mapping found")
                    return True, "no_collection_mapping"
                
                logger.info(f"[Skip Check] {mtm}: Collection name = {collection_name}")
                
                # Generate hash-based index name (system uses MD5 hashing)
                index_name = _generate_index_name(collection_name)
                logger.info(f"[Skip Check] {mtm}: Hash-based index name = {index_name}")
                
                # Check if index exists
                client = get_opensearch_client()
                exists = client.indices.exists(index=index_name)
                logger.info(f"[Skip Check] {mtm}: Index exists = {exists}")
                
                if not exists:
                    logger.info(f"[Skip Check] ❌ {mtm}: Index {index_name} doesn't exist")
                    return True, "index_missing"
                
                # Get document count
                count_response = client.count(index=index_name)
                doc_count = count_response.get('count', 0)
                logger.info(f"[Skip Check] {mtm}: Document count = {doc_count}")
                
                if doc_count == 0:
                    logger.info(f"[Skip Check] ❌ {mtm}: Index {index_name} is empty")
                    return True, "index_empty"
                
                # Get a sample document to check content hash
                search_response = client.search(
                    index=index_name,
                    body={
                        "size": 1,
                        "query": {"match_all": {}},
                        "_source": ["metadata.content_hash", "metadata.ingestion_timestamp", "content_hash", "ingestion_timestamp"]
                    }
                )
                
                if search_response['hits']['total']['value'] == 0:
                    logger.warning(f"[Skip Check] ❌ {mtm}: No documents found in search")
                    return True, "no_documents"
                
                existing_doc = search_response['hits']['hits'][0]['_source']
                # Try both nested and flat structure
                existing_hash = existing_doc.get('content_hash') or existing_doc.get('metadata', {}).get('content_hash')
                logger.info(f"[Skip Check] {mtm}: Existing hash = {existing_hash[:8] if existing_hash else 'None'}...")
                
                if not existing_hash:
                    logger.info(f"[Skip Check] ❌ {mtm}: No content hash found in document")
                    return True, "no_hash"
                
                # Scrape current content to get new hash
                logger.info(f"[Skip Check] {mtm}: Scraping current content to compare hash...")
                scraper_url = os.environ.get('SCRAPER_URL', 'http://host.docker.internal:5000')
                scraper_response = requests.get(
                    f"{scraper_url}/scrape",
                    params={'url': server['url'], 'wait': 10},
                    timeout=120
                )
                
                if scraper_response.status_code != 200:
                    logger.warning(f"[Skip Check] ❌ {mtm}: Scraper failed with status {scraper_response.status_code}")
                    return True, "scraper_error"
                
                scraper_data = scraper_response.json()
                new_text = scraper_data.get('full_text', '')
                new_hash = hashlib.sha256(new_text.encode('utf-8')).hexdigest()
                logger.info(f"[Skip Check] {mtm}: New hash = {new_hash[:8]}...")
                
                if existing_hash == new_hash:
                    logger.info(f"[Skip Check] ✅ {mtm}: UNCHANGED - Hashes match, skipping ingestion")
                    return False, "unchanged"
                else:
                    logger.info(f"[Skip Check] ❌ {mtm}: CHANGED - Hashes differ (old: {existing_hash[:8]}..., new: {new_hash[:8]}...)")
                    return True, "content_changed"
                    
            except Exception as e:
                logger.error(f"[Skip Check] ❌ {mtm}: Exception during check: {type(e).__name__}: {str(e)}")
                logger.exception(e)  # Log full traceback
                return True, "check_error"
        
        # Start background thread to process servers
        def process_servers():
            for server in servers:
                try:
                    bulk_ingestion_state['current_server'] = f"{server['model']} ({server['mtm']})"
                    
                    # Check if re-ingestion is needed
                    needs_reingest, reason = should_reingest(server)
                    
                    if not needs_reingest:
                        bulk_ingestion_state['skipped'].append({
                            'mtm': server['mtm'],
                            'model': server['model'],
                            'reason': reason
                        })
                        logger.info(f"[Bulk Ingestion] ⏭️  Skipped {server['model']} ({server['mtm']})")
                        continue
                    
                    logger.info(f"[Bulk Ingestion] Processing MTM {server['mtm']} - {server['model']} (reason: {reason})")
                    
                    # Call the ingest-sales-manual endpoint internally with MTM-based parameters
                    with app.test_request_context(
                        '/api/ingest-sales-manual',
                        method='POST',
                        json={
                            'mtm': server['mtm'],
                            'server_model': server['model'],
                            'server_name': server['name'],
                            'processor': server['processor'],
                            'url': server['url']
                        }
                    ):
                        response = ingest_sales_manual()
                        if isinstance(response, tuple):
                            response_data, status_code = response
                        else:
                            response_data = response
                            status_code = 200
                        
                        # Note: completed/failed tracking is done in ingest_sales_manual()
                        # which appends the MTM (not model name) to avoid double-counting
                        if status_code == 200:
                            logger.info(f"[Bulk Ingestion] ✓ {server['model']} completed")
                        else:
                            logger.error(f"[Bulk Ingestion] ✗ {server['model']} failed")
                            
                except Exception as e:
                    logger.error(f"[Bulk Ingestion] Error processing {server['model']}: {e}")
            
            # Mark as complete
            bulk_ingestion_state['in_progress'] = False
            bulk_ingestion_state['current_server'] = None
            logger.info(f"[Bulk Ingestion] Complete: {len(bulk_ingestion_state['completed'])} succeeded, {len(bulk_ingestion_state['skipped'])} skipped, {len(bulk_ingestion_state['failed'])} failed")
        
        # Start thread
        import threading
        thread = threading.Thread(target=process_servers, daemon=True)
        thread.start()
        
        logger.info(f"Started bulk ingestion of {len(servers)} servers in background thread (force={force_reingest})")
        
        return jsonify({
            'success': True,
            'message': f'Bulk ingestion started for {len(servers)} servers (force={force_reingest})',
            'total': len(servers),
            'force_reingest': force_reingest
        })
        
    except Exception as e:
        logger.error(f"Error starting bulk ingestion: {e}")
        return jsonify({'error': str(e)}), 500


# ============================================================================
# DAILY SALES MANUAL REFRESH
# Code Engine scraper -> parse + chunk -> compare content hash -> re-index only the families that changed.
# Triggered by POST /api/refresh-manuals (a timer on the LPAR calls it once a day).
# ============================================================================

import threading
from manual_refresh import refresh_family

manual_refresh_state = {
    'in_progress': False, 'force': False, 'started_at': None, 'finished_at': None,
    'current': None, 'total': 0, 'results': []
}
_manual_refresh_lock = threading.Lock()


def _stored_family_state(family):
    """What is indexed for a family: content hash and chunker version (from the chunk metadata) and chunk count."""
    empty = {'hash': None, 'chunker_version': None, 'chunks': 0}
    client = get_opensearch_client()
    index_name = _generate_index_name(get_collection_name_for_family(family))
    if not client.indices.exists(index=index_name):
        return empty
    count = client.count(index=index_name)['count']
    if not count:
        return empty
    hits = client.search(index=index_name, body={
        "size": 1, "query": {"match_all": {}},
        "_source": ["metadata.content_hash", "metadata.chunker_version"]})['hits']['hits']
    meta = hits[0]['_source'].get('metadata', {}) if hits else {}
    return {'hash': meta.get('content_hash'), 'chunker_version': meta.get('chunker_version'), 'chunks': count}


def _reindex_family(source, page, chunks):
    indexed, failed, _ = _index_chunks(get_collection_name_for_family(source['family']), chunks,
                                       source['url'], replace=True)
    return indexed, failed


def _run_manual_refresh(sources, scraper_url, force):
    state = manual_refresh_state
    try:
        try:
            requests.get(f"{scraper_url.rstrip('/')}/health", timeout=90)  # wake Code Engine (cold start)
        except requests.exceptions.RequestException as e:
            logger.warning(f"[Refresh] scraper health check failed ({e}); continuing, scrapes retry")
        for source in sources:
            state['current'] = f"{source.get('name')} ({source['family']})"
            result = refresh_family(source, scraper_url, _stored_family_state, _reindex_family, force)
            state['results'].append(result)
            logger.info(f"[Refresh] {source['family']}: {result['status']} ({result.get('reason')})")
    finally:
        state['in_progress'] = False
        state['current'] = None
        state['finished_at'] = datetime.now().isoformat()
        counts = {}
        for r in state['results']:
            counts[r['status']] = counts.get(r['status'], 0) + 1
        logger.info(f"[Refresh] finished: {counts}")


@app.route('/api/refresh-manuals', methods=['POST'])
def start_manual_refresh():
    """Check the Sales Manuals for changes and re-index the ones that changed.

    Body (all optional): {"force": true} re-index even if the hash matches; {"family": "9080-03"} one family only.
    Returns at once; poll GET /api/refresh-manuals/status.
    """
    data = request.get_json(silent=True) or {}
    scraper_url = os.environ.get('SCRAPER_URL')
    if not scraper_url:
        return jsonify({'error': 'SCRAPER_URL is not set'}), 500
    try:
        with open(SOURCES_FILE, encoding='utf-8') as f:
            sources = [s for ds in json.load(f).get('sets', []) for s in ds.get('sources', [])]
    except FileNotFoundError:
        return jsonify({'error': 'sources.json not found'}), 404
    if data.get('family'):
        sources = [s for s in sources if s['family'] == data['family']]
        if not sources:
            return jsonify({'error': f"unknown family {data['family']}"}), 404

    with _manual_refresh_lock:
        if manual_refresh_state['in_progress']:
            return jsonify({'error': 'refresh already in progress', 'current': manual_refresh_state['current']}), 409
        manual_refresh_state.update(in_progress=True, force=bool(data.get('force')), started_at=datetime.now().isoformat(),
                                    finished_at=None, current=None, total=len(sources), results=[])
    threading.Thread(target=_run_manual_refresh, args=(sources, scraper_url, bool(data.get('force'))),
                     daemon=True).start()
    return jsonify({'success': True, 'total': len(sources), 'force': bool(data.get('force'))})


@app.route('/api/refresh-manuals/status', methods=['GET'])
def manual_refresh_status():
    state = dict(manual_refresh_state)
    counts = {}
    for r in state['results']:
        counts[r['status']] = counts.get(r['status'], 0) + 1
    state['counts'] = counts
    state['done'] = len(state['results'])
    return jsonify(state)


# ============================================================================
# ANNOUNCEMENTS ENDPOINTS
# ============================================================================

@app.route('/api/announcements/scan', methods=['POST'])
def scan_announcements():
    """
    Scan the IBM Power Announcements page and return discovered announcements.
    Detects new vs previously ingested announcements.
    """
    try:
        service = get_announcement_service()
        announcements = service.fetch_announcements_index()
        
        # Check against OpenSearch for existing announcements
        client = get_opensearch_client()
        index_name = _generate_index_name(service.collection_name)
        
        existing_ids = set()
        if client.indices.exists(index=index_name):
            # Query unique announcement IDs
            try:
                res = client.search(
                    index=index_name,
                    body={
                        "size": 0,
                        "aggs": {
                            "unique_ids": {
                                "terms": {
                                    "field": "metadata.announcement_id.keyword",
                                    "size": 1000
                                }
                            }
                        }
                    }
                )
                buckets = res.get('aggregations', {}).get('unique_ids', {}).get('buckets', [])
                existing_ids = {b['key'] for b in buckets}
            except Exception as e:
                logger.warning(f"Could not aggregate existing announcement IDs: {e}")
        
        for ann in announcements:
            ann['is_ingested'] = ann['announcement_id'] in existing_ids
            
        new_count = sum(1 for ann in announcements if not ann['is_ingested'])
        
        return jsonify({
            'success': True,
            'total_found': len(announcements),
            'new_count': new_count,
            'announcements': announcements
        })
    except Exception as e:
        logger.error(f"Error scanning announcements: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/announcements/ingest', methods=['POST'])
def ingest_announcements():
    """
    Ingest specific announcements or all newly discovered announcements.
    """
    try:
        data = request.get_json() or {}
        announcements_to_ingest = data.get('announcements')
        force = data.get('force', False)
        
        service = get_announcement_service()
        client = get_opensearch_client()
        embeddings = get_embeddings()
        index_name = _generate_index_name(service.collection_name)
        
        # Ensure index exists
        _setup_index(index_name, dim=384)
        
        if not announcements_to_ingest:
            # Auto-discover all new
            all_ann = service.fetch_announcements_index()
            announcements_to_ingest = all_ann[:10]  # Ingest top 10 recent announcements by default
        
        results = []
        for ann in announcements_to_ingest:
            url = ann.get('url')
            ann_id = ann.get('announcement_id')
            title = ann.get('title')
            
            logger.info(f"Processing announcement: {title} ({ann_id})")
            
            # Scrape content
            scraped = service.scrape_announcement(url)
            if not scraped or not scraped.get('success'):
                logger.warning(f"Skipping announcement {ann_id} - failed to scrape content")
                results.append({'announcement_id': ann_id, 'status': 'failed', 'reason': 'scrape_failed'})
                continue
            
            # Chunk content
            chunks = service.chunk_announcement(ann, scraped)
            if not chunks:
                logger.warning(f"No chunks extracted for {ann_id}")
                results.append({'announcement_id': ann_id, 'status': 'skipped', 'reason': 'no_chunks'})
                continue
            
            # Embed & Index into OpenSearch
            indexed_count = 0
            for chunk in chunks:
                chunk_text = chunk['text']
                chunk_meta = chunk['metadata']
                
                try:
                    emb = embeddings.embed_query(chunk_text)
                    doc_id = hashlib.md5(f"{ann_id}_{chunk['chunk_index']}_{chunk_text[:50]}".encode()).hexdigest()
                    
                    doc_body = {
                        'text': chunk_text,
                        'embedding': emb,
                        'metadata': chunk_meta
                    }
                    
                    client.index(index=index_name, id=doc_id, body=doc_body)
                    indexed_count += 1
                except Exception as doc_err:
                    logger.error(f"Failed to index chunk {chunk['chunk_index']} for {ann_id}: {doc_err}")
            
            results.append({
                'announcement_id': ann_id,
                'title': title,
                'status': 'indexed',
                'chunks_count': indexed_count
            })
            
        return jsonify({
            'success': True,
            'processed': len(results),
            'results': results
        })
    except Exception as e:
        logger.error(f"Error ingesting announcements: {e}")
        return jsonify({'error': str(e)}), 500





# ============================================================================
# POWER PERFORMANCE ENDPOINT
# ============================================================================

@app.route('/api/performance', methods=['GET', 'POST'])
def performance_api():
    """Direct programmatic access to Power performance lookups, comparisons, and sizing."""
    if request.method == 'POST':
        data = request.get_json() or {}
    else:
        data = request.args.to_dict()
    prompt = data.get('prompt', '')
    if not prompt and request.method == 'GET':
        return jsonify(power_performance_service.get_table_data())
    res = power_performance_service.handle_query(prompt, data)
    if res:
        return jsonify(res)
    return jsonify({'success': False, 'error': 'Could not parse performance query'}), 400


@app.route('/api/performance/table', methods=['GET'])
def performance_table_api():
    """Return consolidated rPerf and CPW benchmark data for the performance explorer."""
    return jsonify(power_performance_service.get_table_data())


# ============================================================================
# HEALTH CHECK
# ============================================================================

@app.route('/health', methods=['GET'])
def health():
    """Health check endpoint"""
    try:
        # Check OpenSearch
        client = get_opensearch_client()
        client.cluster.health()
        opensearch_status = "connected"
    except Exception as e:
        logger.error(f"OpenSearch health check failed: {e}")
        opensearch_status = "disconnected"
    
    # Check LLM service — external OpenAI-compatible /v1/models; Ollama /api/version; llama.cpp /health
    try:
        if LLM_BASE_URL:
            llm_url = f"{LLM_BASE_URL}/v1/models"
        elif os.environ.get('OLLAMA_HOST'):
            llm_url = f"http://{OLLAMA_HOST}:{OLLAMA_PORT}/api/version"
        else:
            llm_url = f"http://{LLAMA_HOST}:{LLAMA_PORT}/health"
        response = requests.get(llm_url, timeout=5)
        llm_status = "connected" if response.status_code == 200 else "disconnected"
    except:
        llm_status = "disconnected"
    
    overall_status = "healthy" if opensearch_status == "connected" else "degraded"
    
    return jsonify({
        'status': overall_status,
        'opensearch': opensearch_status,
        'llm': llm_status
    }), 200 if overall_status == "healthy" else 503

# ============================================================================
# ROOT ENDPOINT
# ============================================================================

@app.route('/', methods=['GET'])
def root():
    """API documentation"""
    return jsonify({
        'service': 'RAG Backend with OpenSearch',
        'version': '3.1.0',
        'endpoints': {
            'collections': {
                'GET /api/collections': 'List all collections',
                'DELETE /api/collections/<name>': 'Drop a collection'
            },
            'documents': {
                'POST /api/load-pdf': 'Load PDF into vector database',
                'POST /ingest-scraped-content': 'Ingest scraped content from Windows scraper',
                'POST /api/search': 'Search for relevant documents'
            },
            'generation': {
                'POST /api/generate': 'Generate LLM response'
            },
            'health': {
                'GET /health': 'Health check'
            }
        }
    })

def _warm_up_models():
    """Load the embedding and reranker models and run one tiny pass through each, so the first real question
    does not pay the roughly 8 s model start-up. Runs in a background thread; failures are only logged."""
    try:
        started = time.time()
        get_embeddings().embed_query("warm up")
        get_reranker_service().rerank("warm up", [{"text": "warm up"}, {"text": "memory"}], top_k=1)
        get_query_classifier()
        logger.info(f"Models warmed up in {time.time() - started:.1f}s")
    except Exception as e:
        logger.warning(f"Model warm-up failed (first question will be slower): {e}")


if os.environ.get('WARM_UP', '1') != '0':
    import threading as _warm_threading
    _warm_threading.Thread(target=_warm_up_models, daemon=True, name='warm-up').start()

if __name__ == '__main__':
    # Create PDF directory if it doesn't exist
    os.makedirs(PDF_DIR, exist_ok=True)
    
    logger.info(f"OpenSearch host: {OPENSEARCH_HOST}:{OPENSEARCH_PORT}")
    logger.info(f"PDF directory: {PDF_DIR}")
    logger.info(f"Docling enabled: {USE_DOCLING}")
    logger.info(f"Docling config: {docling_config_dict()}")
    logger.info("Starting RAG Backend with OpenSearch...")
    
    app.run(host='0.0.0.0', port=8080, debug=False)

# Made with Bob
