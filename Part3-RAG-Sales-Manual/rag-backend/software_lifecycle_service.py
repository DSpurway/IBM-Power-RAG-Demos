"""
Software Lifecycle Service for IBM Power Software Products.

Handles direct table lookups and structured lifecycle date queries for software
products (e.g. IBM i, AIX, PowerHA, PowerVM, PowerSC, Open XL C/C++) from
rag_software_<pid> OpenSearch collections without requiring slow LLM generation.

Provides:
- Exact date extraction by Program Number (PID) and version/VRM (e.g. 7.4, 07.04.00).
- Support status calculation (supported, marketing withdrawn, service discontinued).
- Integration of announcement letter withdrawal/discontinuance updates.
- Full Markdown table payload for Carbon UI table cards.
"""

import logging
import os
import re
import hashlib
from typing import Dict, Optional, List, Any, Tuple

logger = logging.getLogger(__name__)


def software_collection_name(pid: str) -> str:
    """Return the collection name for a PID (e.g. 5770-SS1 -> rag_software_5770_ss1)."""
    return 'rag_software_' + pid.lower().replace('-', '_')


def generate_index_name(collection_name: str, prefix: str = 'rag') -> str:
    """Generate OpenSearch index name: <prefix>_<md5(collection_name)>."""
    return f"{prefix}_{hashlib.md5(collection_name.encode()).hexdigest()}"


# Regex for version tokens: e.g. "7.4", "7.6.0", "v7r4", "1.23", "07.04.00", "17.1.1", "V17"
_VERSION_RE = re.compile(
    r'\b(?:v(?:er(?:sion)?)?\s*)?(\d+(?:\.\d+)+(?:\.\d+)*)\b|\bv(\d)r(\d)\b',
    re.IGNORECASE
)


def extract_version_from_query(query: str) -> Optional[str]:
    """
    Extract version string from a user query.
    Examples:
      'When is IBM i 7.4 withdrawn?' -> '7.4'
      'Lifecycle for 5770-SS1 V7R4' -> '7.4'
      'PowerHA 7.2.10 dates' -> '7.2.10'
      'AIX 7.3 available date' -> '7.3'
    """
    for m in _VERSION_RE.finditer(query):
        if m.group(1):
            return m.group(1)
        if m.group(2) and m.group(3):
            return f"{m.group(2)}.{m.group(3)}"
    return None


def match_version(user_version: str, table_vrm: str) -> bool:
    """
    Check if user_version matches a table VRM string.
    Examples:
      '7.4' matches '07.04.00' -> True
      '7.4.0' matches '07.04.00' -> True
      '1.23' matches '01.23.00' / '1.23.00' -> True
      '7.4' matches '07.05.00' -> False
      '1.2' matches '01.20.00' -> False
    """
    if not user_version or not table_vrm:
        return False
    u_parts = re.findall(r'\d+', user_version)
    t_parts = re.findall(r'\d+', table_vrm)
    if not u_parts or not t_parts:
        return False
    try:
        u_ints = [int(p) for p in u_parts]
        t_ints = [int(p) for p in t_parts]
        return t_ints[:len(u_ints)] == u_ints
    except ValueError:
        return False


# Lifecycle field keywords
_LIFECYCLE_KEYWORDS = {
    'announced': ['announced', 'announcement', 'announce', 'ready-to-order', 'ordered'],
    'available': ['available', 'availability', 'ga', 'general availability', 'ready-to-ship', 'shipped', 'released', 'release date'],
    'withdrawn': ['withdrawn', 'withdrawal', 'withdraw', 'end of marketing', 'eom', 'stop selling', 'stopped selling', 'ordering completion'],
    'discontinued': ['discontinue', 'discontinued', 'discontinuance', 'end of support', 'eos', 'end of service', 'stop supporting', 'service discontinued', 'support completion', 'end of life', 'eol', 'service end', 'support end',
                     'stop being supported', 'stops being supported', 'no longer be supported', 'being supported'],
}

_SUPPORT_STATUS_WORDS = re.compile(
    r'\b(?:still\s+supported|is\s+.*supported|supported\s*\?|support\s+status|under\s+support|out\s+of\s+support|no\s+longer\s+supported)\b',
    re.IGNORECASE
)


def _contains_term(q_lower: str, term: str) -> bool:
    """A term must start a word in the query. Short terms (ga, eos, eom, eol) must be the whole word, so 'ga' does
    not match 'again' and 'eos' does not match 'videos'; longer terms may be a prefix ('discontinue' in 'discontinued')."""
    end = r'(?![a-z0-9])' if len(term) <= 3 else ''
    return re.search(r'(?<![a-z0-9])' + re.escape(term) + end, q_lower) is not None


def detect_lifecycle_field(query: str) -> Optional[str]:
    """Detect specific lifecycle field requested in query, or None for general."""
    q_lower = query.lower()
    
    # Check for specific fields
    for field, terms in _LIFECYCLE_KEYWORDS.items():
        if any(_contains_term(q_lower, term) for term in terms):
            return field
            
    if _SUPPORT_STATUS_WORDS.search(query):
        return 'discontinued'
        
    return None


# "What versions of PowerSC are there?" is answered by the lifecycle table, which lists every release.
# Not "which versions need AIX 7.3" or "what versions work with ...": those are requirement questions.
_VERSION_LIST_RE = re.compile(r'\b(?:what|which|list|show|all|how\s+many)\b[^?]*\b(?:versions|releases)\b', re.IGNORECASE)
_REQUIREMENT_WORDS_RE = re.compile(r'\b(?:require[sd]?|requirements?|need(?:s|ed)?|compatible|compatibility|work(?:s)?\s+with|runs?\s+on|minimum|maximum)\b', re.IGNORECASE)


def is_software_lifecycle_query(query: str) -> bool:
    """Return True if query is asking about software lifecycle dates, versions, or support status."""
    q_lower = query.lower()
    if _VERSION_LIST_RE.search(query) and not _REQUIREMENT_WORDS_RE.search(query):
        return True
    lifecycle_terms = [
        'lifecycle', 'life cycle', 'announced', 'announcement', 'available', 'availability',
        'withdrawn', 'withdrawal', 'withdraw', 'discontinue', 'discontinued', 'discontinuance',
        'end of support', 'end of service', 'end of marketing', 'supported', 'support status',
        'eos', 'eom', 'when was', 'when is', 'when did', 'when will', 'when does', 'when do',
        'what date', 'dates for', 'what are the dates', 'stop supporting', 'stop selling'
    ]
    return any(term in q_lower for term in lifecycle_terms)


def _clean_product_name(product_name: str, pid: str) -> str:
    """Ensure clean 'Name (PID)' representation without duplicate prefixes/suffixes."""
    name = (product_name or pid).strip()
    name = re.sub(r'\s*\(' + re.escape(pid) + r'\)\s*$', '', name, flags=re.IGNORECASE).strip()
    if not name or name.upper() == pid.upper():
        return pid
    return f"{name} ({pid})"


class SoftwareLifecycleService:
    """Service for deterministic direct software lifecycle table lookups."""

    def __init__(self, opensearch_client=None, index_prefix='rag'):
        self.client = opensearch_client
        self.index_prefix = index_prefix

    def parse_lifecycle_table(self, text: str) -> Tuple[List[Dict[str, Any]], List[str], str]:
        """
        Parse Markdown table into list of row dicts, headers list, and clean raw table markdown.
        """
        lines = [l.strip() for l in text.split('\n') if l.strip()]
        table_lines = [l for l in lines if l.startswith('|')]
        if len(table_lines) < 2:
            return [], [], ""

        raw_table = "\n".join(table_lines)
        header_line = table_lines[0]
        headers = [c.strip() for c in header_line.split('|')[1:-1]]

        col_map = {}
        for idx, col in enumerate(headers):
            c_low = col.lower()
            if 'program' in c_low or 'type' in c_low or 'model' in c_low or 'pid' in c_low:
                col_map['pid'] = idx
            elif 'vrm' in c_low or 'version' in c_low or 'release' in c_low:
                col_map['vrm'] = idx
            elif 'announc' in c_low or 'ready-to-order' in c_low:
                col_map['announced'] = idx
            elif 'avail' in c_low or 'ready-to-ship' in c_low:
                col_map['available'] = idx
            elif 'withdr' in c_low or 'market' in c_low:
                col_map['withdrawn'] = idx
            elif 'discontin' in c_low or 'service' in c_low or 'support' in c_low:
                col_map['discontinued'] = idx

        rows = []
        for line in table_lines[2:]:
            if not line.startswith('|'):
                continue
            cells = [c.strip() for c in line.split('|')[1:-1]]
            if not cells:
                continue

            row_pid = cells[col_map['pid']] if 'pid' in col_map and col_map['pid'] < len(cells) else ""
            row_vrm = cells[col_map['vrm']] if 'vrm' in col_map and col_map['vrm'] < len(cells) else ""
            row_ann = cells[col_map['announced']] if 'announced' in col_map and col_map['announced'] < len(cells) else "-"
            row_avail = cells[col_map['available']] if 'available' in col_map and col_map['available'] < len(cells) else "-"
            row_with = cells[col_map['withdrawn']] if 'withdrawn' in col_map and col_map['withdrawn'] < len(cells) else "-"
            row_disc = cells[col_map['discontinued']] if 'discontinued' in col_map and col_map['discontinued'] < len(cells) else "-"

            if not row_vrm and row_pid:
                row_vrm = row_pid

            rows.append({
                'pid': row_pid or "-",
                'vrm': row_vrm or "-",
                'announced': row_ann or "-",
                'available': row_avail or "-",
                'withdrawn': row_with or "-",
                'discontinued': row_disc or "-",
                'raw': line
            })

        return rows, headers, raw_table

    def lookup(self, pid: str, query: str, field: Optional[str] = None, version: Optional[str] = None) -> Dict[str, Any]:
        """
        Execute deterministic software lifecycle lookup from OpenSearch index rag_software_<pid>.
        """
        if not self.client:
            return {'success': False, 'error': 'OpenSearch client not initialized'}

        collection = software_collection_name(pid)
        index_name = generate_index_name(collection, self.index_prefix)

        if not self.client.indices.exists(index=index_name):
            return {
                'success': False,
                'error': f'Index for {pid} ({collection}) does not exist'
            }

        # 1. Search for lifecycle table chunk
        search_body = {
            "size": 5,
            "_source": ["text", "metadata"],
            "query": {
                "bool": {
                    "should": [
                        {"match_phrase": {"text": "Product life cycle dates"}},
                        {"term": {"metadata.section_type.keyword": "lifecycle_table"}}
                    ]
                }
            }
        }

        try:
            res = self.client.search(index=index_name, body=search_body)
            hits = res.get('hits', {}).get('hits', [])
        except Exception as e:
            logger.error(f"Error querying lifecycle table for {pid}: {e}")
            return {'success': False, 'error': str(e)}

        if not hits:
            return {
                'success': False,
                'error': f'No lifecycle table found for {pid}'
            }

        top_hit = hits[0]
        hit_text = top_hit['_source'].get('text', '')
        metadata = top_hit['_source'].get('metadata', {})
        product_name = metadata.get('product_name') or metadata.get('product_id') or pid
        source_url = metadata.get('source') or metadata.get('source_url') or metadata.get('url')

        rows, headers, raw_table = self.parse_lifecycle_table(hit_text)
        if not rows:
            return {
                'success': False,
                'error': f'Could not parse lifecycle table from {pid} chunk'
            }

        # Filter rows for this specific PID if the table contains multiple PIDs
        pid_matched_rows = [r for r in rows if r['pid'].upper() == pid.upper()]
        if pid_matched_rows:
            active_rows = pid_matched_rows
        else:
            active_rows = rows

        # 2. Extract version and field from query if not provided
        target_version = version or extract_version_from_query(query)
        target_field = field or detect_lifecycle_field(query)

        # 3. Check for announcement chunks for later withdrawal / discontinuance dates
        announcement_notes = self._get_announcement_lifecycle_notes(index_name, pid)

        # 4. Generate answer
        answer = self._format_answer(
            pid=pid,
            product_name=product_name,
            rows=active_rows,
            target_version=target_version,
            target_field=target_field,
            query=query,
            announcement_notes=announcement_notes
        )

        return {
            'success': True,
            'answer': answer,
            'product_id': pid,
            'product_name': product_name,
            'field': target_field or 'all',
            'version': target_version,
            'table_data': raw_table,
            'source_url': source_url,
            'source_filename': f"{_clean_product_name(product_name, pid)} Sales Manual",
            'chunks_found': len(hits),
            'method': 'software_table_lookup'
        }

    def _get_announcement_lifecycle_notes(self, index_name: str, pid: str) -> List[Dict[str, str]]:
        """Check for announcement chunks with effective withdrawal or discontinuance dates."""
        notes = []
        try:
            res = self.client.search(index=index_name, body={
                "size": 10,
                "_source": ["text", "metadata"],
                "query": {
                    "bool": {
                        "must": [
                            {"term": {"metadata.doc_type.keyword": "announcement"}}
                        ]
                    }
                }
            })
            hits = res.get('hits', {}).get('hits', [])
            for h in hits:
                meta = h['_source'].get('metadata', {})
                ann_id = meta.get('announcement_id')
                pub = meta.get('published')
                text = h['_source'].get('text', '')
                
                for line in text.split('\n'):
                    if pid.upper() in line.upper() and '|' in line:
                        cells = [c.strip() for c in line.split('|')[1:-1]]
                        for c in cells:
                            date_m = re.search(r'\b(?:\d{1,2}\s+[A-Za-z]+\s+\d{4}|\d{4}-\d{2}-\d{2})\b', c)
                            if date_m:
                                eff_date = date_m.group(0)
                                if 'discontinue support' in text.lower() or 'support lifecycle completion' in text.lower():
                                    action_type = 'Support discontinuance'
                                else:
                                    action_type = 'Marketing withdrawal'
                                notes.append({
                                    'announcement_id': ann_id,
                                    'published': pub,
                                    'action_type': action_type,
                                    'date': eff_date,
                                    'summary': f"{action_type} effective {eff_date} (Announcement {ann_id}, published {pub})"
                                })
                                break
        except Exception as e:
            logger.debug(f"Announcement check for {pid} failed: {e}")
        return notes

    def _format_answer(
        self,
        pid: str,
        product_name: str,
        rows: List[Dict[str, Any]],
        target_version: Optional[str],
        target_field: Optional[str],
        query: str,
        announcement_notes: List[Dict[str, str]]
    ) -> str:
        """Construct clear, accurate response text."""
        disp_name = _clean_product_name(product_name, pid)

        # Case A: Specific version requested
        if target_version:
            matched_rows = [r for r in rows if match_version(target_version, r['vrm']) or target_version in r['vrm']]
            if matched_rows:
                row = matched_rows[0]
                vrm = row['vrm']
                
                if target_field == 'withdrawn':
                    date = row['withdrawn']
                    if date and date != '-':
                        return f"{disp_name} version {vrm} was withdrawn from marketing on {date}."
                    else:
                        ann_with = [n for n in announcement_notes if 'withdrawal' in n['action_type'].lower()]
                        if ann_with:
                            return f"In the Sales Manual, {disp_name} version {vrm} has no marketing withdrawal date listed ('-'). However, {ann_with[0]['summary']}."
                        return f"{disp_name} version {vrm} has no marketing withdrawal date announced (currently marketed)."

                elif target_field == 'available':
                    date = row['available']
                    ann = row['announced']
                    if date and date != '-':
                        return f"{disp_name} version {vrm} became available on {date} (announced {ann})."
                    return f"{disp_name} version {vrm} availability date is not specified in the Sales Manual."

                elif target_field == 'announced':
                    date = row['announced']
                    if date and date != '-':
                        return f"{disp_name} version {vrm} was announced on {date}."
                    return f"{disp_name} version {vrm} announcement date is not specified in the Sales Manual."

                elif target_field == 'discontinued':
                    date = row['discontinued']
                    withdrawn = row['withdrawn']
                    is_status_q = bool(_SUPPORT_STATUS_WORDS.search(query))
                    
                    if date and date != '-':
                        if is_status_q:
                            return f"Service for {disp_name} version {vrm} discontinued on {date} (marketing withdrawal was {withdrawn})."
                        return f"Service discontinuation (end of support) for {disp_name} version {vrm} is {date} (marketing withdrawal was {withdrawn})."
                    else:
                        ann_eos = [n for n in announcement_notes if 'support' in n['action_type'].lower() or 'discontinuance' in n['action_type'].lower()]
                        if ann_eos:
                            return f"In the Sales Manual, {disp_name} version {vrm} has no service discontinuance date listed ('-'). However, {ann_eos[0]['summary']}."
                        return f"{disp_name} version {vrm} is currently under support (no service discontinuation date has been announced)."

                else:
                    lines = [
                        f"Lifecycle dates for {disp_name} version {vrm}:",
                        f"- **Announced:** {row['announced']}",
                        f"- **Available:** {row['available']}",
                        f"- **Marketing Withdrawn:** {row['withdrawn']}",
                        f"- **Service Discontinued:** {row['discontinued']}"
                    ]
                    return "\n".join(lines)
            else:
                available_vrms = ", ".join(r['vrm'] for r in rows if r['vrm'] != '-')
                return (
                    f"Version {target_version} was not found in the lifecycle table for {disp_name}. "
                    f"The Sales Manual lists the following releases: {available_vrms}."
                )

        # Footnote from announcements if available
        ann_footnote = ""
        if announcement_notes:
            ann_lines = ["\n\n**Later Announcement Updates:**"]
            for n in announcement_notes:
                ann_lines.append(f"- {n['summary']}")
            ann_footnote = "\n".join(ann_lines)

        # Case B: No specific version requested, but specific field requested
        if target_field == 'withdrawn':
            lines = [f"Marketing withdrawal dates for {disp_name}:"]
            for r in rows:
                lines.append(f"- **Version {r['vrm']}:** {r['withdrawn']}")
            return "\n".join(lines) + ann_footnote

        elif target_field == 'discontinued':
            lines = [f"Service discontinuance / End of Support dates for {disp_name}:"]
            for r in rows:
                lines.append(f"- **Version {r['vrm']}:** {r['discontinued']} (Withdrawn: {r['withdrawn']})")
            return "\n".join(lines) + ann_footnote

        elif target_field == 'announced':
            lines = [f"Announcement dates for {disp_name}:"]
            for r in rows:
                lines.append(f"- **Version {r['vrm']}:** {r['announced']}")
            return "\n".join(lines) + ann_footnote

        elif target_field == 'available':
            lines = [f"Availability dates for {disp_name}:"]
            for r in rows:
                lines.append(f"- **Version {r['vrm']}:** {r['available']}")
            return "\n".join(lines) + ann_footnote

        # Case C: General lifecycle summary for all versions
        lines = [f"Product life cycle dates for {disp_name}:\n"]
        for r in rows:
            status = "Supported" if r['discontinued'] == '-' else f"Service Discontinued {r['discontinued']}"
            if r['withdrawn'] != '-' and r['discontinued'] == '-':
                status = f"Marketing Withdrawn {r['withdrawn']} (Supported)"
            lines.append(f"- **Version {r['vrm']}:** Announced {r['announced']} | Available {r['available']} | Withdrawn {r['withdrawn']} | {status}")

        return "\n".join(lines) + ann_footnote
