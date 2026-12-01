"""
Software product name -> Program Number lookup.

Users type a product name or fragment ("PowerHA", "BRMS", "IBM i", "Open XL C/C++").
This module matches them against the software catalogue (software_programs.json) and
the software manuals index (software_manuals_index.json) and returns the matching
Program Numbers with display names.

If exactly one PID matches, the caller can proceed immediately.
If several match, the caller returns a pid_clarification_needed response so the user
can pick, exactly like the hardware MTM clarification.

The collection to search for a PID is  rag_software_<pid_lower_underscored>
(e.g. 5765-H39 -> rag_software_5765_h39).
"""

import json
import logging
import os
import re
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

# Catalogue files are co-located in the Docker image at /app/
_HERE = os.path.dirname(os.path.abspath(__file__))
_CATALOGUE_PATH = os.path.join(_HERE, 'software_programs.json')
_INDEX_PATH = os.path.join(_HERE, 'software_manuals_index.json')

_catalogue: Optional[dict] = None
_index: Optional[dict] = None


def _load() -> Tuple[dict, dict]:
    global _catalogue, _index
    if _catalogue is None:
        try:
            with open(_CATALOGUE_PATH, encoding='utf-8') as f:
                _catalogue = json.load(f)
        except Exception as e:
            logger.warning(f"software_programs.json not found: {e}")
            _catalogue = {}
    if _index is None:
        try:
            with open(_INDEX_PATH, encoding='utf-8') as f:
                _index = json.load(f)
        except Exception as e:
            logger.warning(f"software_manuals_index.json not found: {e}")
            _index = {}
    return _catalogue, _index


def software_collection(pid: str) -> str:
    """rag_software_5765_h39  (matches the ingest script's naming)."""
    return 'rag_software_' + pid.lower().replace('-', '_')


# ---------------------------------------------------------------------------
# PID detection in a free-text question (deterministic, no LLM)
# ---------------------------------------------------------------------------
_PID_RE = re.compile(r'\b(\d{4}-[A-Z0-9]{2,4})\b', re.IGNORECASE)


# PIDs that must never become search targets — administrative/umbrella programmes
# Keep in sync with scrape_software_manuals.ADMIN_PIDS
ADMIN_PIDS = frozenset({"5733-ITL", "5733-NKY"})


def find_pids_in_query(query: str) -> List[str]:
    """Return explicit Program Numbers typed by the user (e.g. '5770-SS1', '5765-H39')."""
    catalogue, index = _load()
    known = (set(catalogue.keys()) | {p for p in index if index[p]}) - ADMIN_PIDS
    found = []
    for m in _PID_RE.finditer(query):
        pid = m.group(1).upper()
        if pid in known:
            found.append(pid)
    return found


# ---------------------------------------------------------------------------
# Name-based search
# ---------------------------------------------------------------------------

def _pid_display_name(pid: str, catalogue: dict, index: dict, query_tokens: list = None) -> str:
    """Best display name for a PID, for the clarification pick list.

    If query_tokens is given and the catalogue name does not match any token but the
    index title does, prefer the index title (better describes why this PID was matched).
    """
    idx = index.get(pid)
    idx_title = (idx.get('title', '') if idx else '').strip()
    cat_entry = catalogue.get(pid)
    cat_name = ((cat_entry.get('name') or cat_entry.get('shortname') or '') if cat_entry else '').strip()

    if query_tokens:
        cat_matches = _score(query_tokens, cat_name) > 0
        idx_matches = _score(query_tokens, idx_title) > 0
        if idx_matches and not cat_matches and idx_title:
            return f"{idx_title} ({pid})"

    if cat_name:
        return f"{cat_name} ({pid})"
    if idx_title:
        return f"{idx_title} ({pid})"
    return pid


def _searchable(text: str) -> str:
    return re.sub(r'[^a-z0-9 ]', ' ', text.lower())


def _stem(word: str) -> str:
    """Fold a trailing plural 's' so 'compiler' matches 'Compilers'."""
    return word[:-1] if len(word) > 3 and word.endswith('s') and not word.endswith('ss') else word


def _words(text: str) -> set:
    return {_stem(w) for w in _searchable(text).split()}


def _score(query_tokens: List[str], candidate: str) -> int:
    """Count how many query_tokens appear as whole words in the candidate string."""
    words = _words(candidate)
    return sum(1 for t in query_tokens if t in words)


# Words that are real words in some product name (so the vocabulary filter keeps them) but that,
# in a question, are ordinary wording. e.g. "was" is the WAS in "updates for WAS V9", and
# "lifecycle" is in "Modernization Engine for Lifecycle Integration". Everything else that is not
# in a product name is dropped by the vocabulary filter in search_by_name, so it needs no entry.
_WORDING_COLLISIONS = frozenset({
    'and', 'are', 'edition', 'has', 'information', 'license', 'licensed', 'lifecycle', 'of', 'on',
    'program', 'server', 'service', 'support', 'system', 'use', 'version', 'was', 'with', 'the',
})
# A word in more than this share of product names ("IBM", "for") identifies no product
_GENERIC_SHARE = 0.5


# Abbreviations users type that are not in the catalogue names
_ALIASES = {'brms': 'backup recovery media services'}

# "IBM i" on its own means the operating system
_IBM_I_RE = re.compile(r'\bibm\s*i\b', re.IGNORECASE)
IBM_I_PID = '5770-SS1'

# Version numbers such as 7.3 or 7.2.10 (a prefix of the catalogue's version counts)
_VERSION_RE = re.compile(r'\b\d+\.\d+(?:\.\d+)*\b')


def search_by_name(query: str, min_score: int = 1) -> List[Tuple[str, str]]:
    """
    Search for software products matching the query.

    Returns a list of (pid, display_name) sorted by match score descending, keeping only the
    best-scoring matches (a name that matches more of the question beats one that matches less).
    Only PIDs that have a software manual OR a rag_software_* collection (letter chunks)
    are returned — this ensures there is actually something to retrieve.

    min_score: minimum number of query tokens that must match (default 1).
    """
    catalogue, index = _load()

    # Only words that occur in a product name can identify a product, so the finite set of
    # product-name words is the vocabulary. Words outside it (question wording, verbs, lifecycle
    # terms) are dropped without needing to be listed.
    texts = [entry.get('name', '') + ' ' + entry.get('shortname', '') for pid, entry in catalogue.items()
             if pid not in ADMIN_PIDS]
    texts += [entry.get('title', '') for pid, entry in index.items()
              if entry and pid not in catalogue and pid not in ADMIN_PIDS]
    name_words = [_words(text) for text in texts]
    vocabulary = {w for words in name_words for w in words
                  if sum(w in ws for ws in name_words) <= _GENERIC_SHARE * len(name_words)}
    versions = _VERSION_RE.findall(query)
    raw_tokens = _searchable(_VERSION_RE.sub(' ', query)).split()
    raw_tokens = [w for t in raw_tokens for w in _ALIASES.get(t, t).split()]
    tokens = [_stem(t) for t in raw_tokens if len(t) >= 3]
    tokens = [t for t in tokens if t in vocabulary and t not in _WORDING_COLLISIONS]
    if not tokens:
        if _IBM_I_RE.search(query) and (IBM_I_PID in catalogue or index.get(IBM_I_PID)):
            return [(IBM_I_PID, _pid_display_name(IBM_I_PID, catalogue, index))]
        return []

    def score_of(text: str) -> int:
        return _score(tokens, text) + sum(1 for v in versions if v in text.lower())

    scored: List[Tuple[int, str, str]] = []
    seen_pids = set(ADMIN_PIDS)  # pre-seed seen with admin PIDs so they are never scored

    # Score every PID in the catalogue (has a licence, authoritative names)
    for pid, entry in catalogue.items():
        if pid in seen_pids:
            continue
        name = entry.get('name', '') + ' ' + entry.get('shortname', '')
        score = score_of(name)
        if _score(tokens, name) >= min_score:
            seen_pids.add(pid)
            display = _pid_display_name(pid, catalogue, index, tokens)
            scored.append((score, pid, display))
            # Also add PIDs this licence covers (variants / duration SKUs)
            for variant in entry.get('also_covers', []):
                if variant not in seen_pids:
                    seen_pids.add(variant)
                    scored.append((score, variant, _pid_display_name(variant, catalogue, index, tokens)))
            for variant in entry.get('variants', []):
                if variant not in seen_pids:
                    seen_pids.add(variant)
                    scored.append((score, variant, _pid_display_name(variant, catalogue, index, tokens)))

    # Score PIDs from the manuals index that aren't in the catalogue
    for pid, entry in index.items():
        if pid in seen_pids or entry is None:
            continue
        name = entry.get('title', '')
        score = score_of(name)
        if _score(tokens, name) >= min_score:
            seen_pids.add(pid)
            display = _pid_display_name(pid, catalogue, index, tokens)
            scored.append((score, pid, display))

    # Best matches only, sorted by PID for a stable pick list
    if not scored:
        # "IBM i" plus words that name nothing in the catalogue still means the operating system
        if _IBM_I_RE.search(query) and (IBM_I_PID in catalogue or index.get(IBM_I_PID)):
            return [(IBM_I_PID, _pid_display_name(IBM_I_PID, catalogue, index))]
        return []
    best = max(s for s, _, _ in scored)
    scored = sorted((x for x in scored if x[0] == best), key=lambda x: x[1])
    # A bare Program Number tells the user nothing in a pick list: drop those when named ones exist
    named = [x for x in scored if x[2] != x[1]]
    scored = named or scored
    return [(pid, display) for _, pid, display in scored]


# ---------------------------------------------------------------------------
# Convenience: detect whether a question is likely about software
# ---------------------------------------------------------------------------

# Software-specific signal words that do not appear in hardware queries
_SW_SIGNALS = re.compile(
    r'\b(?:licen[cs]e|licen[cs]ing|program(?:\s+number)?|product\s+id|'
    r'software|IBM\s*i\b|AIX\b|VIOS\b|PowerVM\b|PowerVC\b|PowerHA\b|'
    r'PowerSC\b|HMC\b|BRMS|backup.*recovery|db2\b|websphere\b|'
    r'5[67]\d{2}-[A-Z0-9]{2,4}\b)\b',  # explicit PID-like token
    re.IGNORECASE,
)

# Hardware-only tokens that override a software signal
_HW_SIGNALS = re.compile(
    r'\b(?:feature\s+code|activation|chassis|rack|PCIe|adapter|DIMM|'
    r'E\d{3,4}|S\d{3,4}|L\d{3,4}|H\d{3,4}|LC\d{3,4}|IC\d{3,4})\b',
    re.IGNORECASE,
)


def is_software_query(query: str) -> bool:
    """
    Return True when the query is most likely about an IBM software product
    (not a hardware server).  Heuristic only; the caller may also check
    find_pids_in_query() to be certain.
    """
    has_sw = bool(_SW_SIGNALS.search(query))
    has_hw = bool(_HW_SIGNALS.search(query))
    return has_sw and not has_hw
