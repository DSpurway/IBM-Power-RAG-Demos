"""
Guard against degenerate LLM output.

The Spyre-hosted Granite model sometimes derails in the middle of a long answer, usually while copying a passage of the
context word for word, and produces unrelated multilingual tokens ("... Live Partition Mobility move Plydeen o(newState ...
Netflix Gladiator ..."). This is a model-serving fault, not bad data (the source text is clean), so the backend checks every
free-text software answer against the context it was given and throws away answers that do not pass.

Checks (all deterministic):
  1. replacement characters (U+FFFD) or non-Latin letters that the context does not contain;
  2. every quoted passage (double quotes, 25+ characters) must appear in the context, segment by segment where the quote is
     shortened with "...".
"""

import re
import unicodedata
from typing import Optional

_QUOTE_RE = re.compile(r'["\u201c]([^"\u201c\u201d]{25,}?)["\u201d]', re.DOTALL)
_ELLIPSIS_RE = re.compile(r'\.{3,}|\u2026')
_MIN_SEGMENT = 20


def _norm(text: str) -> str:
    text = unicodedata.normalize('NFKC', text).lower()
    text = re.sub(r'[\u2018\u2019]', "'", text)
    text = re.sub(r'[^\w\s]', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def _foreign_letters(text: str) -> int:
    """Letters outside the Latin script (Cyrillic, CJK, Hangul ...)."""
    return sum(1 for ch in text if ch.isalpha() and ord(ch) > 0x24F)


def degenerate_reason(answer: str, context: str) -> Optional[str]:
    """Return why the answer looks broken, or None when it passes."""
    if not answer or not answer.strip():
        return 'empty answer'

    if '\ufffd' in answer and '\ufffd' not in context:
        return 'replacement characters in answer'
    if _foreign_letters(answer) > _foreign_letters(context) + 2:
        return 'non-Latin text that is not in the context'

    ctx = _norm(context)
    for m in _QUOTE_RE.finditer(answer):
        for segment in _ELLIPSIS_RE.split(m.group(1)):
            seg = _norm(segment)
            if len(seg) >= _MIN_SEGMENT and seg not in ctx:
                return f'quoted text not found in context: "{segment.strip()[:60]}"'
    return None
