"""
Withdrawal status of a Sales Manual feature, judged against today's date.

The manual words every withdrawal the same way - "No longer available as of January 12, 2024" - whether that
date has passed or is still a few months away (dates are published ahead of time so sellers and customers can
react). The wording alone therefore cannot say whether a feature can still be ordered; the date has to be
compared with today.

    available   no withdrawal date in the manual
    announced   a withdrawal date that is still in the future: can be ordered until then
    withdrawn   the date is today or in the past
"""

import logging
from datetime import date, datetime
from typing import Optional

logger = logging.getLogger(__name__)

AVAILABLE = 'available'
ANNOUNCED = 'announced'
WITHDRAWN = 'withdrawn'


def parse_withdrawal_date(text: Optional[str]) -> Optional[date]:
    """'January 12, 2024' (or 'Jan 12, 2024') -> date; None if it is not in that form."""
    if not text:
        return None
    cleaned = text.strip().replace('.', '')
    for fmt in ('%B %d, %Y', '%b %d, %Y'):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def withdrawal_state(date_text: Optional[str], today: Optional[date] = None) -> str:
    """AVAILABLE, ANNOUNCED or WITHDRAWN for the date text found in the manual.

    A date that cannot be read is treated as WITHDRAWN (the behaviour before dates were compared) and logged.
    """
    if not date_text:
        return AVAILABLE
    when = parse_withdrawal_date(date_text)
    if when is None:
        logger.warning(f"Could not read withdrawal date {date_text!r}; treating the feature as withdrawn")
        return WITHDRAWN
    return ANNOUNCED if (today or date.today()) < when else WITHDRAWN
