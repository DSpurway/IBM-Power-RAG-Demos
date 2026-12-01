"""
Software licence lookup: "Can I move <program> to another server?" answered from the licence file, no LLM.

Data (built on the laptop by laptop-scraper/fetch_licences.py):
  software_programs.json   Program Number -> licence id (and duration SKUs under `variants`)
  software_licences.json   licence id -> transfer clause (verbatim), class, effective date, link;
                           plus the standard terms used when the licence has no transfer clause
                           (Product Attachment for Programs Z126-6556 1.b, IPLA i125-3301 Part 1 7.h)

Answer order: the Program's own licence -> standard terms (Z126-6556) -> IPLA. The answer always names the document it
quotes. It reflects IBM's standard terms only; negotiated contracts or Passport Advantage terms can differ.
"""

import json
import logging
import os
import re
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_HERE = os.path.dirname(os.path.abspath(__file__))
_CATALOGUE_PATH = os.path.join(_HERE, 'software_programs.json')
_LICENCES_PATH = os.path.join(_HERE, 'software_licences.json')

_catalogue: Optional[dict] = None
_licences: Optional[dict] = None

_MOVE_VERB = re.compile(r'\b(move|moves|moved|moving|movable|moveable|transfer|transfers|transferred|transferring|relocate|relocated|relocating)\b',
                        re.IGNORECASE)
_MOVE_CONTEXT = re.compile(
    r'\b(server|servers|machine|machines|system|systems|lpar|lpars|enterprise|licen[cs]e|licen[cs]ed|entitlement|another|between)\b',
    re.IGNORECASE)


def is_licence_move_query(query: str) -> bool:
    """True for questions about moving/transferring a program between machines (answered from the licence)."""
    return bool(_MOVE_VERB.search(query) and _MOVE_CONTEXT.search(query))


def _load():
    global _catalogue, _licences
    if _catalogue is None:
        try:
            with open(_CATALOGUE_PATH, encoding='utf-8') as f:
                _catalogue = json.load(f)
        except Exception as e:
            logger.warning(f"software_programs.json not loaded: {e}")
            _catalogue = {}
    if _licences is None:
        try:
            with open(_LICENCES_PATH, encoding='utf-8') as f:
                _licences = json.load(f)
        except Exception as e:
            logger.warning(f"software_licences.json not loaded: {e}")
            _licences = {}
    return _catalogue, _licences


def _record_for(pid: str, catalogue: dict) -> Optional[dict]:
    if pid in catalogue:
        return catalogue[pid]
    for rec in catalogue.values():  # duration SKUs (5771-S2S ...) share the base program's licence
        if pid in rec.get('variants', []):
            return rec
    return None


def _quote(text: str, limit: int = 1500) -> str:
    """Blockquote the text; cut at a paragraph boundary when long."""
    paras, out, size = [p for p in text.split('\n\n') if p.strip()], [], 0
    for p in paras:
        if out and size + len(p) > limit:
            out.append('(clause continues in the licence)')
            break
        out.append(p)
        size += len(p)
    return '\n'.join('> ' + p for p in '\n\n'.join(out).split('\n'))


def _standard_terms(defaults: dict) -> str:
    z = defaults.get('Z126-6556')
    if not z:
        return ''
    return (f"\n\n**Standard terms ({z['title']}, section {z['section']}):**\n{_quote(z['clause'])}")


def lookup_move(pid: str) -> Dict[str, Any]:
    """Deterministic answer about moving the Program `pid` to another machine."""
    catalogue, data = _load()
    licences, defaults = data.get('licences', {}), data.get('default_terms', {})
    rec = _record_for(pid, catalogue)
    if not rec or rec.get('licence_id') not in licences:
        return {'success': False, 'error': f'No licence on file for {pid}'}

    lic = licences[rec['licence_id']]
    name = (rec.get('name') or pid).strip()
    disp = f"{name} ({pid})" if pid not in name else name
    cls, clause = lic['transfer_class'], lic.get('transfer_clause')
    cited = f"IBM licence {lic['licence_id']} ({lic.get('shortname') or name}, effective {lic.get('effective_date')})"
    clause_block = f"\n\n**{cited}, {lic.get('section')}:**\n{_quote(clause)}" if clause else ''

    if cls == 'movable_within_enterprise':
        head = (f"**Yes, within your Enterprise.** The licence for {disp} lets you move the Program to another machine "
                f"within your Enterprise, subject to your entitlement. It may not be transferred to another party, and "
                f"you may need extra entitlement if the new machine is larger.")
    elif cls == 'not_movable':
        head = f"**No.** The licence for {disp} does not allow the Program to be moved or transferred."
    elif cls == 'other_party_only':
        head = (f"The licence for {disp} restricts transfer of the Program to another party, but it does not say that you "
                f"may move it between your own machines. The standard IBM terms (below) limit use to your Enterprise.")
        clause_block += _standard_terms(defaults)
    elif cls == 'needs_review':
        head = (f"The licence for {disp} has a transfer section that I cannot reduce to a yes or no. "
                f"Please read it below or check with IBM.")
    else:  # no_clause
        head = (f"The licence for {disp} has no transfer section, so the standard IBM terms apply: Programs are for use "
                f"within your Enterprise only and may not be sublicensed, assigned or transferred unless the licence "
                f"or IBM expressly permits it.")
        clause_block = _standard_terms(defaults) + f"\n\nThe Program's own licence is {cited}."

    answer = (f"{head}{clause_block}\n\nThis is IBM's standard licence. A negotiated contract or Passport Advantage "
              f"terms can differ, so confirm with your IBM representative for a specific deal.")
    return {
        'success': True, 'answer': answer, 'product_id': pid, 'product_name': name,
        'licence_id': lic['licence_id'], 'transfer_class': cls,
        'source_url': lic['url'], 'source_filename': f"IBM licence {lic['licence_id']}",
    }
