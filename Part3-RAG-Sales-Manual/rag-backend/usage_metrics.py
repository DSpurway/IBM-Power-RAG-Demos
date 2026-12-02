"""
Usage counters and user feedback for the Sales Manual Assistant.

Deliberately small:
- Usage: only counts. Every /api/generate request adds to a per-day counter (outcome, query type,
  processing method, total milliseconds). The question text is NOT stored.
- Feedback: thumbs up/down from the chat UI. A thumbs-down keeps the question, the answer and the
  comment, so the problem can be investigated. A thumbs-up keeps only the counts and any comment.

Data lives in a small SQLite file under SA_DATA_DIR (default /data, a persistent volume on the LPAR).
If the file cannot be written, the failure is logged and the assistant carries on answering questions.

Optional: set SLACK_WEBHOOK_URL (a Slack incoming webhook) and every thumbs-down is also posted there, with
a link to the Feedback page if SA_PUBLIC_URL is set. A Slack failure is logged and never affects the user.

Endpoints (registered with init_app):
  POST /api/feedback        body from the UI feedback popup (see feedback())
  GET  /api/metrics         daily and monthly counts (?days=31, max 366)
  GET  /api/feedback        recent feedback, newest first (?limit=50, ?negative=1)
"""

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import requests
from flask import Blueprint, g, jsonify, request

logger = logging.getLogger(__name__)

bp = Blueprint('usage_metrics', __name__)

_lock = threading.Lock()

# A request that carries one of these is the user's answer to a clarification question,
# not a new question.
FOLLOW_UP_FIELDS = ('server_mtm', 'server_model', 'lifecycle_field', 'product_id')

_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_daily (
    day TEXT NOT NULL,
    followup INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    query_type TEXT NOT NULL,
    method TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    total_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, followup, outcome, query_type, method)
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    positive INTEGER NOT NULL,
    categories TEXT,
    text TEXT,
    question TEXT,
    answer TEXT,
    query_type TEXT,
    method TEXT
);
"""


def _db_path() -> str:
    return os.path.join(os.environ.get('SA_DATA_DIR', '/data'), 'usage.db')


def _connect() -> sqlite3.Connection:
    path = _db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.executescript(_SCHEMA)
    return conn


def _today() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%d')


def classify_outcome(status: int, body: dict) -> str:
    """answered | clarification | error"""
    body = body or {}
    if status >= 400 or body.get('success') is False:
        return 'error'
    if str(body.get('query_type', '')).endswith('_clarification_needed'):
        return 'clarification'
    return 'answered'


def is_follow_up(request_body: dict) -> bool:
    return any((request_body or {}).get(f) for f in FOLLOW_UP_FIELDS)


def record_request(status: int, request_body: dict, response_body: dict, elapsed_ms: int) -> None:
    """Add one /api/generate request to today's counters. Never raises."""
    try:
        response_body = response_body or {}
        outcome = classify_outcome(status, response_body)
        row = (
            _today(),
            1 if is_follow_up(request_body) else 0,
            outcome,
            str(response_body.get('query_type') or 'unknown'),
            str(response_body.get('processing_method') or 'unknown'),
        )
        with _lock:
            conn = _connect()
            try:
                with conn:
                    conn.execute(
                        "INSERT INTO usage_daily (day, followup, outcome, query_type, method, count, total_ms) "
                        "VALUES (?, ?, ?, ?, ?, 1, ?) "
                        "ON CONFLICT(day, followup, outcome, query_type, method) "
                        "DO UPDATE SET count = count + 1, total_ms = total_ms + excluded.total_ms",
                        row + (int(elapsed_ms),),
                    )
            finally:
                conn.close()
    except Exception as e:
        logger.warning(f"usage counter not recorded: {e}")


def _clip(value, limit):
    return None if value is None else str(value)[:limit]


def save_feedback(data: dict) -> int:
    """Store one feedback record and return its id. A thumbs-up drops the question and answer."""
    positive = bool(data.get('positive'))
    categories = data.get('categories') or []
    with _lock:
        conn = _connect()
        try:
            with conn:
                cur = conn.execute(
                    "INSERT INTO feedback (ts, positive, categories, text, question, answer, query_type, method) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                        1 if positive else 0,
                        json.dumps([str(c)[:100] for c in categories][:20]),
                        _clip(data.get('text'), 2000),
                        None if positive else _clip(data.get('question'), 1000),
                        None if positive else _clip(data.get('answer'), 4000),
                        _clip(data.get('query_type'), 100),
                        _clip(data.get('method'), 100),
                    ),
                )
                return cur.lastrowid
        finally:
            conn.close()


def _slack_escape(text) -> str:
    return str(text or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def slack_message(data: dict) -> str:
    lines = [":thumbsdown: *Thumbs-down on the Sales Manual Assistant*",
             f"*Question:* {_slack_escape(_clip(data.get('question'), 500)) or '(not recorded)'}"]
    categories = ', '.join(str(c) for c in (data.get('categories') or []))
    if categories:
        lines.append(f"*Reason:* {_slack_escape(categories)}")
    if data.get('text'):
        lines.append(f"*Comment:* {_slack_escape(_clip(data['text'], 1000))}")
    lines.append(f"*Answer shown:* {_slack_escape(_clip(data.get('answer'), 600)) or '(not recorded)'}")
    if data.get('method'):
        lines.append(f"*How it was answered:* {_slack_escape(data['method'])}")
    base = os.environ.get('SA_PUBLIC_URL', '').rstrip('/')
    if base:
        lines.append(f"<{base}/#/feedback|Open the Feedback page>")
    return '\n'.join(lines)


def _post_to_slack(url: str, text: str) -> None:
    try:
        r = requests.post(url, json={'text': text}, timeout=10)
        if r.status_code >= 300:
            logger.warning(f"Slack webhook answered HTTP {r.status_code}")
    except Exception as e:
        logger.warning(f"Slack notification failed: {e}")


def notify_slack(data: dict) -> None:
    """Post a thumbs-down to Slack in the background. Does nothing without SLACK_WEBHOOK_URL."""
    url = os.environ.get('SLACK_WEBHOOK_URL', '').strip()
    if not url or data.get('positive'):
        return
    threading.Thread(target=_post_to_slack, args=(url, slack_message(data)), daemon=True).start()


def _usage_totals(conn, start: str, group: str) -> list:
    rows = conn.execute(
        f"SELECT {group} AS period, "
        "SUM(CASE WHEN followup = 0 THEN count ELSE 0 END), "
        "SUM(CASE WHEN outcome = 'answered' THEN count ELSE 0 END), "
        "SUM(CASE WHEN outcome = 'clarification' THEN count ELSE 0 END), "
        "SUM(CASE WHEN outcome = 'error' THEN count ELSE 0 END), "
        "SUM(CASE WHEN outcome = 'answered' THEN total_ms ELSE 0 END) "
        "FROM usage_daily WHERE day >= ? GROUP BY period ORDER BY period",
        (start,),
    ).fetchall()
    return [{
        'period': period,
        'asked': asked,
        'answered': answered,
        'clarifications': clar,
        'errors': errors,
        'avg_answer_ms': round(answered_ms / answered) if answered else None,
    } for period, asked, answered, clar, errors, answered_ms in rows]


def _feedback_totals(conn, start: str, group: str) -> dict:
    rows = conn.execute(
        f"SELECT {group} AS period, SUM(positive), SUM(1 - positive) FROM feedback "
        "WHERE substr(ts, 1, 10) >= ? GROUP BY period",
        (start,),
    ).fetchall()
    return {period: {'positive': up, 'negative': down} for period, up, down in rows}


def summary(days: int = 31) -> dict:
    """Daily counts for the last `days` days and monthly counts for the months they touch."""
    days = max(1, min(int(days), 366))
    start = (datetime.now(timezone.utc) - timedelta(days=days - 1)).strftime('%Y-%m-%d')
    month_start = start[:7] + '-01'
    no_feedback = {'positive': 0, 'negative': 0}
    with _lock:
        conn = _connect()
        try:
            daily = _usage_totals(conn, start, "day")
            monthly = _usage_totals(conn, month_start, "substr(day, 1, 7)")
            by_method = conn.execute(
                "SELECT method, SUM(count) FROM usage_daily WHERE day >= ? AND outcome = 'answered' "
                "GROUP BY method ORDER BY 2 DESC",
                (start,),
            ).fetchall()
            fb_daily = _feedback_totals(conn, start, "substr(ts, 1, 10)")
            fb_monthly = _feedback_totals(conn, month_start, "substr(ts, 1, 7)")
        finally:
            conn.close()
    for row in daily:
        row.update(fb_daily.get(row['period'], no_feedback))
        row['day'] = row.pop('period')
    for row in monthly:
        row.update(fb_monthly.get(row['period'], no_feedback))
        row['month'] = row.pop('period')
    return {
        'since': start,
        'daily': daily,
        'monthly': monthly,
        'answered_by_method': {m: n for m, n in by_method},
    }


def recent_feedback(limit: int = 50, negative_only: bool = False) -> list:
    limit = max(1, min(int(limit), 500))
    where = "WHERE positive = 0" if negative_only else ""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT id, ts, positive, categories, text, question, answer, query_type, method "
                f"FROM feedback {where} ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    keys = ('id', 'ts', 'positive', 'categories', 'text', 'question', 'answer', 'query_type', 'method')
    out = []
    for r in rows:
        rec = dict(zip(keys, r))
        rec['positive'] = bool(rec['positive'])
        rec['categories'] = json.loads(rec['categories'] or '[]')
        out.append(rec)
    return out


@bp.route('/api/feedback', methods=['POST'])
def feedback():
    data = request.get_json(silent=True) or {}
    if 'positive' not in data:
        return jsonify({'success': False, 'error': "'positive' is required"}), 400
    try:
        feedback_id = save_feedback(data)
        notify_slack(data)
        return jsonify({'success': True, 'id': feedback_id})
    except Exception as e:
        logger.warning(f"feedback not saved: {e}")
        return jsonify({'success': False, 'error': 'feedback could not be saved'}), 500


@bp.route('/api/feedback', methods=['GET'])
def list_feedback():
    try:
        return jsonify({'feedback': recent_feedback(
            request.args.get('limit', 50, type=int), request.args.get('negative') in ('1', 'true'))})
    except Exception as e:
        logger.warning(f"feedback not read: {e}")
        return jsonify({'success': False, 'error': 'feedback could not be read'}), 500


@bp.route('/api/metrics', methods=['GET'])
def metrics():
    try:
        return jsonify(summary(request.args.get('days', 31, type=int)))
    except Exception as e:
        logger.warning(f"metrics not read: {e}")
        return jsonify({'success': False, 'error': 'metrics could not be read'}), 500


def init_app(app) -> None:
    """Register the endpoints and count every /api/generate request once it has been answered."""
    app.register_blueprint(bp)

    @app.before_request
    def _start_timer():
        if request.path == '/api/generate':
            g._usage_started = time.time()

    @app.after_request
    def _count_request(response):
        if request.path == '/api/generate' and request.method == 'POST' and hasattr(g, '_usage_started'):
            record_request(
                response.status_code,
                request.get_json(silent=True),
                response.get_json(silent=True),
                int((time.time() - g._usage_started) * 1000),
            )
        return response
