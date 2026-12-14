"""
RPQ lookup (Request for Price Quotation).

RPQs make less standard options orderable. They are published as IBM Announcement letters on IBM
Documentation, not on the IBM Power Announcements page, there are thousands of them (many not for
Power) and they change often, so they are NOT ingested. A question about an RPQ is answered by
running the same search a person would run on IBM Documentation (announcement letters) and showing
the best matches:

    "rpq 8A2966"                          -> search "8A2966"
    "is there an RPQ for a DIMM on S1112" -> search "RPQ DIMM S1112"

The search is done by the Code Engine scraper's /rpq-search endpoint (it renders the search page in
Chrome; plain HTTP gets 403 from IBM Docs, and /docs/api is disallowed by robots.txt). The result is
only the top of IBM's ranking, and only RPQs IBM shows externally. If the scraper cannot be reached
the answer is a link to the same search.

No LLM is involved: the answer is built from the fields in IBM's result snippets.
"""

import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

SEARCH_URL = 'https://www.ibm.com/docs/en/search/{term}?type=announcement'
MAX_SHOWN = 8
CACHE_TTL_SECONDS = int(os.environ.get('RPQ_CACHE_TTL', '3600'))

# 8A2966, 8B1234, 8S1881, 9Q9400: a digit, a letter and four digits. Only 8x and 9x are recognised in a question
# (a wider pattern would catch "4Q2026"); in a search result, which is already an RPQ letter, any digit will do.
RPQ_NUMBER_RE = re.compile(r'(?<![A-Z0-9])([89][A-Z]\d{4})(?![A-Z0-9])', re.IGNORECASE)
_CARD_NUMBER = r'(\d[A-Z]\d{4})'
_RPQ_WORD_RE = re.compile(r'\bP?RPQs?\b|request\s+for\s+price\s+quotations?', re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-/.]*")
# Words that say nothing about which RPQ is wanted.
_STOP_WORDS = frozenset("""
a an and any are as at be been by can could do does for from get give have how i if in is it its list me
my need of on or please show so some tell that the there these this to us want we what which who with would
you your rpq rpqs prpq prpqs request price quotation quotations ibm power system systems server servers
available exist exists find looking look
""".split())

_cache: Dict[str, tuple] = {}


def is_rpq_query(query: str) -> bool:
    """True when the question says RPQ / PRPQ / "request for price quotation", or names an RPQ number."""
    return bool(_RPQ_WORD_RE.search(query) or RPQ_NUMBER_RE.search(query))


def search_term(query: str) -> str:
    """
    The text to type into the IBM Documentation search box.
    An RPQ number on its own ("rpq 8A2966"); otherwise "RPQ" plus the words that identify the option
    and server ("RPQ DIMM S1112"). '' when nothing is left to search for.
    """
    number = RPQ_NUMBER_RE.search(query)
    if number:
        return number.group(1).upper()
    words = [t for t in _TOKEN_RE.findall(query) if t.lower().strip('.-/') not in _STOP_WORDS]
    return ('RPQ ' + ' '.join(words[:8])) if words else ''


def search_link(term: str) -> str:
    return SEARCH_URL.format(term=quote(term))


def fetch_search(term: str) -> Dict[str, Any]:
    """Ask the scraper to run the IBM Docs announcement search. Raises on any failure."""
    scraper_url = os.environ.get('SCRAPER_URL', '').rstrip('/')
    if not scraper_url:
        raise RuntimeError('SCRAPER_URL is not set')
    cached = _cache.get(term.lower())
    if cached and time.time() - cached[0] < CACHE_TTL_SECONDS:
        return cached[1]
    try:
        requests.get(f'{scraper_url}/health', timeout=90)  # wakes Code Engine after a cold start
    except requests.RequestException as e:
        logger.warning(f'RPQ: scraper health check failed: {e}')
    resp = requests.get(f'{scraper_url}/rpq-search', params={'q': term}, timeout=150)
    resp.raise_for_status()
    data = resp.json()
    if not data.get('success'):
        raise RuntimeError(data.get('error', 'scraper returned success=false'))
    _cache[term.lower()] = (time.time(), data)
    return data


def _plain(text: str) -> str:
    return re.sub(r'\s+', ' ', text or '').strip()


def parse_card(card: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    One search result -> RPQ fields, or None when the result is not an RPQ letter.
    Snippet layout: "RPQ Number: 8A2966 Created: 12/04/2026 Revised: 12/04/2026 [Withdrawal 02/18/2025]
    RPQ/PRPQ Machine Type and Model Market AP, ... Machine 9242-21B,9242-21T Lead time 1 Ordering I-listed ..."
    """
    title = _plain(card.get('title', ''))
    summary = _plain(card.get('summary', ''))
    in_title = re.match(_CARD_NUMBER + r'\b', title, re.IGNORECASE)
    in_summary = re.search(r'RPQ Number:\s*' + _CARD_NUMBER, summary, re.IGNORECASE)
    if not (in_title or in_summary):
        return None
    number = (in_title or in_summary).group(1).upper()

    def grab(pattern: str) -> Optional[str]:
        m = re.search(pattern, summary, re.IGNORECASE)
        return m.group(1) if m else None

    machine_part = re.search(r'Machine(.*?)Lead time', summary, re.IGNORECASE)
    mtms = sorted(set(re.findall(r'\d{4}-[A-Z0-9]{3}', machine_part.group(1)))) if machine_part else []
    return {
        'number': number,
        'title': re.sub(r'^\d[A-Z]\d{4}\s*[-–]?\s*', '', title) or title,
        'url': card.get('url'),
        'created': grab(r'Created:\s*(\d{2}/\d{2}/\d{4})'),
        'revised': grab(r'Revised:\s*(\d{2}/\d{2}/\d{4})'),
        'withdrawn': grab(r'Withdrawal:?\s+(\d{2}/\d{2}/\d{4})'),
        'machines': mtms,
        'lead_time': grab(r'Lead time\s+(\S+)'),
        'ordering': (lambda o: re.sub(r'\s+', '', o) if o else None)(grab(r'Ordering\s+([A-Za-z]-\s?[Ll]isted)')),
    }


def rpqs_from_cards(cards: List[Dict[str, Any]], number: Optional[str] = None) -> List[Dict[str, Any]]:
    """RPQ letters among the results, in IBM's order. A searched-for RPQ number goes first."""
    found = [r for r in (parse_card(c) for c in cards) if r]
    if number:
        found.sort(key=lambda r: r['number'] != number.upper())  # stable: keeps IBM's order otherwise
    return found


def _line(r: Dict[str, Any]) -> str:
    head = f"- **[{r['number']}]({r['url']})** {r['title']}" if r.get('url') else f"- **{r['number']}** {r['title']}"
    facts = []
    if r['machines']:
        facts.append('machines ' + ', '.join(r['machines']))
    if r['ordering']:
        facts.append(r['ordering'])
    if r['lead_time']:
        facts.append(f"lead time {r['lead_time']}")
    if r['revised']:
        facts.append(f"revised {r['revised']}")
    if r['withdrawn']:
        facts.append(f"**withdrawn {r['withdrawn']}**")
    return head + (' (' + '; '.join(facts) + ')' if facts else '')


_CAVEAT = ("This is the top of IBM's search results, not a complete list, and it only includes RPQs IBM shows "
           'externally. Open the RPQ for the full description, prerequisites and ordering instructions.')


def format_answer(term: str, rpqs: List[Dict[str, Any]], total: Optional[int]) -> str:
    link = search_link(term)
    if not rpqs:
        return (f'I searched IBM Documentation announcement letters for "{term}" and none of the top results '
                f'is an RPQ. Try the RPQ number, or "RPQ" plus the part and server (for example "RPQ DIMM S1112"). '
                f'You can also run the search yourself: [{term}]({link}).')
    shown = rpqs[:MAX_SHOWN]
    more = f' ({total:,} announcement letters match in all)' if total else ''
    lines = [f'I searched IBM Documentation announcement letters for "{term}"{more}. '
             f'These RPQs are the best matches:', ''] + [_line(r) for r in shown]
    if len(rpqs) > len(shown):
        lines.append(f'- and {len(rpqs) - len(shown)} more in [the search]({link})')
    lines += ['', f'{_CAVEAT} [Run this search on IBM Documentation]({link}).']
    return '\n'.join(lines)


def _help_answer() -> str:
    return ('An RPQ (Request for Price Quotation) makes a less standard option orderable. RPQs are published as IBM '
            'announcement letters, not in the Sales Manuals. Give me an RPQ number (for example 8A2966), or the '
            'option and the server (for example "RPQ for a DIMM on the S1112"), and I will search IBM Documentation '
            'for matching RPQs. You can also search [IBM Documentation announcement letters]'
            '(https://www.ibm.com/docs/en/search/RPQ?type=announcement) yourself.')


def handle_query(prompt: str, data: Optional[dict] = None,
                 fetch: Callable[[str], Dict[str, Any]] = fetch_search) -> Dict[str, Any]:
    """Build the /api/generate response for an RPQ question."""
    base = {'success': True, 'query_type': 'rpq_lookup', 'ai_services_used': ['rpq_search'],
            'processing_method': 'rpq_announcement_search'}
    term = search_term(prompt)
    if not term:
        return {**base, 'content': _help_answer()}

    link = search_link(term)
    try:
        result = fetch(term)
    except Exception as e:  # scraper down, cold start timeout, IBM changed the page...
        logger.warning(f'RPQ search for "{term}" failed: {e}')
        return {**base, 'source_url': link, 'processing_method': 'rpq_search_link',
                'content': (f'I could not run the IBM Documentation search just now. You can run it yourself: '
                            f'[{term}]({link}). Choose "IBM Announcement letters" if it is not already selected.')}

    number = RPQ_NUMBER_RE.search(prompt)
    rpqs = rpqs_from_cards(result.get('results', []), number.group(1) if number else None)
    logger.info(f'RPQ search "{term}": {len(result.get("results", []))} results, {len(rpqs)} RPQs')
    return {**base, 'content': format_answer(term, rpqs, result.get('total')), 'source_url': link,
            'rpq_count': len(rpqs)}
