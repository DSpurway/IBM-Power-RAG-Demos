"""Progress and answer-token events for /api/generate/stream.

/api/generate does all of its work in one long function and answers with one JSON document, which takes up to a
minute when the LLM writes the answer (the shared Spyre model produces about 8 tokens a second). The streaming
endpoint runs that same function in a worker thread and attaches a sink to the thread. Anything that wants to be
seen while the answer is being built calls progress(); the LLM calls go through post_llm(), which, when a sink is
attached, asks the model for a streamed answer and passes each piece of text to the sink as it arrives.

When no sink is attached (every ordinary /api/generate call, and the unit tests) post_llm() is a plain
requests.post() and progress() does nothing, so the behaviour is unchanged.

Events given to the sink are (kind, data) tuples:
    ('progress', {'text': 'Searching the Sales Manual'})
    ('answer_reset', {})                a new LLM attempt starts: drop any text streamed so far
    ('answer_delta', {'text': '...'})   the next piece of the answer text
"""
import json
import logging
import threading

import requests

logger = logging.getLogger(__name__)

_local = threading.local()


def attach(sink) -> None:
    """Send this thread's events to sink(kind, data)."""
    _local.sink = sink


def detach() -> None:
    _local.sink = None


def active() -> bool:
    return getattr(_local, 'sink', None) is not None


def _emit(kind, data) -> None:
    sink = getattr(_local, 'sink', None)
    if sink is None:
        return
    try:
        sink(kind, data)
    except Exception as e:  # a broken consumer must never break the answer
        logger.debug(f"stream sink failed: {e}")


def progress(text) -> None:
    """Tell the user what the assistant is doing now. No effect outside a streamed request."""
    _emit('progress', {'text': text})


class _Result:
    """The part of a requests.Response that the answer code uses (status_code, json, raise_for_status)."""

    def __init__(self, status_code, payload, response=None):
        self.status_code = status_code
        self._payload = payload
        self._response = response

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self._response is not None:
            self._response.raise_for_status()


def _delta(line, openai):
    """The text carried by one streamed line, or None. Returns '' for a line that carries none."""
    if openai:
        if not line.startswith('data:'):
            return ''
        body = line[5:].strip()
        if body == '[DONE]':
            return None
        try:
            choice = (json.loads(body).get('choices') or [{}])[0]
        except ValueError:
            return ''
        return (choice.get('delta') or {}).get('content') or ''
    try:
        chunk = json.loads(line)
    except ValueError:
        return ''
    if chunk.get('done'):
        return None
    return (chunk.get('message') or {}).get('content') or ''


def post_llm(url, payload, timeout):
    """requests.post(url, json=payload, timeout=timeout) for a chat call (OpenAI-compatible or Ollama /api/chat).

    With a sink attached the answer is streamed and each piece is passed on as it arrives; the result still looks
    like the non-streamed response (json() holds the whole text), so callers need no changes.
    """
    if not active() or 'messages' not in payload:
        return requests.post(url, json=payload, timeout=timeout)

    openai = '/v1/' in url
    body = dict(payload, stream=True)
    _emit('answer_reset', {})
    progress('Writing the answer')
    parts = []
    with requests.post(url, json=body, stream=True, timeout=timeout) as response:
        if response.status_code != 200:
            return _Result(response.status_code, None, response)
        # chunk_size=1: read what has arrived instead of waiting for a full buffer, so text shows as it is written
        for raw in response.iter_lines(chunk_size=1, decode_unicode=True):
            if not raw:
                continue
            piece = _delta(raw if isinstance(raw, str) else raw.decode('utf-8', 'replace'), openai)
            if piece is None:
                break
            if piece:
                parts.append(piece)
                _emit('answer_delta', {'text': piece})
    text = ''.join(parts)
    shape = {'choices': [{'message': {'content': text}}]} if openai else {'message': {'content': text}}
    return _Result(200, shape)


def stream_events(run, on_done=None):
    """Run run() in a worker thread and return its events as a text/event-stream Flask response.

    run() must return (flask_response, status), as a Flask view does; it is called inside a copy of the current
    request context, with this thread's events (progress, answer_reset, answer_delta) sent on the way. The last
    event is always
        event: final   data: {"status": <int>, "body": {...JSON of the response...}}
    on_done(status, body), when given, is called once the answer is ready (for usage counting).
    """
    import queue
    from flask import Response, copy_current_request_context, stream_with_context

    events = queue.Queue()

    def sse(kind, data):
        return f"event: {kind}\ndata: {json.dumps(data)}\n\n"

    @copy_current_request_context
    def work():
        attach(lambda kind, data: events.put(sse(kind, data)))
        try:
            response, status = run()
            body = response.get_json(silent=True)
            if body is None:
                body, status = {'error': 'unexpected response'}, 500
            if on_done:
                try:
                    on_done(status, body)
                except Exception as e:
                    logger.warning(f"on_done failed: {e}")
            events.put(sse('final', {'status': status, 'body': body}))
        except Exception as e:
            logger.error(f"Streaming request failed: {e}")
            events.put(sse('final', {'status': 500, 'body': {'error': str(e)}}))
        finally:
            detach()
            events.put(None)

    threading.Thread(target=work, daemon=True).start()

    def body_stream():
        while True:
            try:
                item = events.get(timeout=15)
            except queue.Empty:
                yield ': keep-alive\n\n'  # keeps proxies from closing a quiet connection
                continue
            if item is None:
                return
            yield item

    return Response(stream_with_context(body_stream()), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
