import json
import unittest
from unittest import mock

import answer_stream


class FakeStreamResponse:
    """A streamed requests response: iter_lines yields the given lines."""

    def __init__(self, lines, status_code=200):
        self.status_code = status_code
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_lines(self, chunk_size=512, decode_unicode=False):
        for line in self._lines:
            yield line if decode_unicode else line.encode('utf-8')

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def openai_lines(*pieces):
    lines = []
    for piece in pieces:
        lines.append('data: ' + json.dumps({'choices': [{'delta': {'content': piece}}]}))
        lines.append('')
    lines.append('data: [DONE]')
    return lines


def ollama_lines(*pieces):
    lines = [json.dumps({'message': {'content': p}, 'done': False}) for p in pieces]
    lines.append(json.dumps({'message': {'content': ''}, 'done': True}))
    return lines


class Collector:
    def __init__(self):
        self.events = []

    def __call__(self, kind, data):
        self.events.append((kind, data))


class PostLlmTest(unittest.TestCase):
    def tearDown(self):
        answer_stream.detach()

    def test_without_sink_it_is_a_plain_post(self):
        with mock.patch('answer_stream.requests.post') as post:
            result = answer_stream.post_llm('http://llm/v1/chat/completions', {'messages': []}, 30)
        post.assert_called_once_with('http://llm/v1/chat/completions', json={'messages': []}, timeout=30)
        self.assertIs(result, post.return_value)

    def test_progress_without_sink_does_nothing(self):
        answer_stream.progress('Searching')  # must not raise

    def test_openai_stream_emits_deltas_and_returns_whole_text(self):
        sink = Collector()
        answer_stream.attach(sink)
        fake = FakeStreamResponse(openai_lines('The E980 ', 'supports ', '64 TB.'))
        with mock.patch('answer_stream.requests.post', return_value=fake) as post:
            result = answer_stream.post_llm('http://llm/v1/chat/completions', {'messages': [], 'stream': False}, 30)
        self.assertTrue(post.call_args.kwargs['json']['stream'])
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['choices'][0]['message']['content'], 'The E980 supports 64 TB.')
        kinds = [k for k, _ in sink.events]
        self.assertEqual(kinds[0], 'answer_reset')
        self.assertIn(('progress', {'text': 'Writing the answer'}), sink.events)
        deltas = [d['text'] for k, d in sink.events if k == 'answer_delta']
        self.assertEqual(deltas, ['The E980 ', 'supports ', '64 TB.'])

    def test_ollama_stream(self):
        sink = Collector()
        answer_stream.attach(sink)
        fake = FakeStreamResponse(ollama_lines('Hello ', 'there'))
        with mock.patch('answer_stream.requests.post', return_value=fake):
            result = answer_stream.post_llm('http://ollama:11434/api/chat', {'messages': []}, 30)
        self.assertEqual(result.json()['message']['content'], 'Hello there')
        self.assertEqual([d['text'] for k, d in sink.events if k == 'answer_delta'], ['Hello ', 'there'])

    def test_each_attempt_starts_with_a_reset(self):
        sink = Collector()
        answer_stream.attach(sink)
        with mock.patch('answer_stream.requests.post',
                        side_effect=[FakeStreamResponse(openai_lines('a')), FakeStreamResponse(openai_lines('b'))]):
            answer_stream.post_llm('http://llm/v1/chat/completions', {'messages': []}, 30)
            answer_stream.post_llm('http://llm/v1/chat/completions', {'messages': []}, 30)
        self.assertEqual([k for k, _ in sink.events].count('answer_reset'), 2)

    def test_error_status_is_passed_on_without_text(self):
        sink = Collector()
        answer_stream.attach(sink)
        fake = FakeStreamResponse([], status_code=503)
        with mock.patch('answer_stream.requests.post', return_value=fake):
            result = answer_stream.post_llm('http://llm/v1/chat/completions', {'messages': []}, 30)
        self.assertEqual(result.status_code, 503)
        with self.assertRaises(RuntimeError):
            result.raise_for_status()
        self.assertNotIn('answer_delta', [k for k, _ in sink.events])

    def test_payload_without_messages_is_not_streamed(self):
        answer_stream.attach(Collector())
        with mock.patch('answer_stream.requests.post') as post:
            answer_stream.post_llm('http://llama/completion', {'prompt': 'x'}, 30)
        post.assert_called_once()

    def test_a_failing_sink_does_not_break_the_answer(self):
        def broken(kind, data):
            raise ValueError('boom')
        answer_stream.attach(broken)
        fake = FakeStreamResponse(openai_lines('ok'))
        with mock.patch('answer_stream.requests.post', return_value=fake):
            result = answer_stream.post_llm('http://llm/v1/chat/completions', {'messages': []}, 30)
        self.assertEqual(result.json()['choices'][0]['message']['content'], 'ok')


def events_of(raw):
    out = []
    for block in raw.strip().split('\n\n'):
        lines = block.split('\n')
        if lines[0].startswith(':'):
            continue
        out.append((lines[0][len('event: '):], json.loads(lines[1][len('data: '):])))
    return out


class StreamEventsTest(unittest.TestCase):
    """stream_events() on a bare Flask app: the order of events, the final body and error handling."""

    def make_client(self, view):
        from flask import Flask
        app = Flask(__name__)
        app.add_url_rule('/stream', 'stream', view, methods=['POST'])
        return app.test_client()

    def test_events_arrive_in_order_and_end_with_the_final_answer(self):
        from flask import jsonify
        done = []

        def generate():
            answer_stream.progress('Understanding your question')
            result = answer_stream.post_llm('http://llm/v1/chat/completions', {'messages': []}, 30)
            return jsonify({'success': True, 'content': result.json()['choices'][0]['message']['content']}), 200

        client = self.make_client(lambda: answer_stream.stream_events(generate, lambda s, b: done.append((s, b))))
        fake = FakeStreamResponse(openai_lines('Hello ', 'world'))
        with mock.patch('answer_stream.requests.post', return_value=fake):
            resp = client.post('/stream')
            events = events_of(resp.get_data(as_text=True))
        self.assertEqual(resp.mimetype, 'text/event-stream')
        self.assertEqual(resp.headers['X-Accel-Buffering'], 'no')
        kinds = [k for k, _ in events]
        self.assertEqual(kinds[0], 'progress')
        self.assertIn('answer_delta', kinds)
        self.assertEqual(kinds[-1], 'final')
        self.assertEqual(events[-1][1], {'status': 200, 'body': {'success': True, 'content': 'Hello world'}})
        self.assertEqual(done, [(200, {'success': True, 'content': 'Hello world'})])

    def test_a_question_answered_without_the_llm_sends_only_the_final_event(self):
        from flask import jsonify
        client = self.make_client(lambda: answer_stream.stream_events(lambda: (jsonify({'content': 'table'}), 200)))
        events = events_of(client.post('/stream').get_data(as_text=True))
        self.assertEqual(events, [('final', {'status': 200, 'body': {'content': 'table'}})])

    def test_an_error_status_is_passed_through(self):
        from flask import jsonify
        client = self.make_client(lambda: answer_stream.stream_events(lambda: (jsonify({'error': 'nope'}), 404)))
        events = events_of(client.post('/stream').get_data(as_text=True))
        self.assertEqual(events, [('final', {'status': 404, 'body': {'error': 'nope'}})])

    def test_an_exception_becomes_a_final_error_event(self):
        def crashing():
            raise RuntimeError('boom')
        client = self.make_client(lambda: answer_stream.stream_events(crashing))
        final = events_of(client.post('/stream').get_data(as_text=True))[-1]
        self.assertEqual(final[0], 'final')
        self.assertEqual(final[1]['status'], 500)

    def test_the_sink_is_detached_afterwards(self):
        from flask import jsonify
        client = self.make_client(lambda: answer_stream.stream_events(lambda: (jsonify({}), 200)))
        client.post('/stream').get_data()
        self.assertFalse(answer_stream.active())



if __name__ == '__main__':
    unittest.main()
