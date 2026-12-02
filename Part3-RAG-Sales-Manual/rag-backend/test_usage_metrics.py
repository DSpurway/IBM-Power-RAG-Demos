"""Tests for usage_metrics.py (counts and feedback, no question text in the usage counters)."""
from unittest import mock
import os
import sqlite3
import sys
import tempfile
import pathlib
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from flask import Flask, jsonify, request

import usage_metrics


def make_client():
    app = Flask(__name__)

    @app.route('/api/generate', methods=['POST'])
    def generate():
        q = (request.get_json() or {}).get('prompt', '')
        if q == 'boom':
            return jsonify({'success': False, 'content': 'bad'}), 400
        if q == 'which':
            return jsonify({'success': True, 'query_type': 'pid_clarification_needed',
                            'processing_method': 'software_name_search'})
        return jsonify({'success': True, 'query_type': 'table_lookup', 'processing_method': 'hybrid_table_lookup'})

    usage_metrics.init_app(app)
    return app.test_client()


class UsageMetricsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['SA_DATA_DIR'] = self.tmp.name
        self.client = make_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts_questions_clarifications_and_errors(self):
        self.client.post('/api/generate', json={'prompt': 'which'})
        self.client.post('/api/generate', json={'prompt': 'E980 withdrawn', 'product_id': '5765-SC2'})  # follow-up
        self.client.post('/api/generate', json={'prompt': 'E980 withdrawn'})
        self.client.post('/api/generate', json={'prompt': 'boom'})
        m = self.client.get('/api/metrics').get_json()
        self.assertEqual(len(m['daily']), 1)
        day = m['daily'][0]
        self.assertEqual(day['asked'], 3)           # the follow-up is not a new question
        self.assertEqual(day['clarifications'], 1)
        self.assertEqual(day['answered'], 2)
        self.assertEqual(day['errors'], 1)
        self.assertEqual(m['monthly'][0]['asked'], 3)
        self.assertEqual(m['answered_by_method'], {'hybrid_table_lookup': 2})

    def test_question_text_is_not_stored_in_usage_counters(self):
        self.client.post('/api/generate', json={'prompt': 'a very distinctive question'})
        raw = sqlite3.connect(os.path.join(self.tmp.name, 'usage.db'))
        dump = ' '.join(str(c) for row in raw.execute('SELECT * FROM usage_daily') for c in row)
        raw.close()
        self.assertNotIn('distinctive', dump)

    def test_negative_feedback_keeps_context_positive_does_not(self):
        r = self.client.post('/api/feedback', json={
            'positive': False, 'text': 'wrong server', 'categories': ['Inaccurate'],
            'question': 'What versions of PowerSC?', 'answer': 'Two versions', 'query_type': 'rag', 'method': 'full_rag'})
        self.assertTrue(r.get_json()['success'])
        self.client.post('/api/feedback', json={'positive': True, 'question': 'secret q', 'answer': 'secret a'})
        fb = self.client.get('/api/feedback').get_json()['feedback']
        self.assertEqual(len(fb), 2)
        up, down = fb[0], fb[1]  # newest first
        self.assertTrue(up['positive'])
        self.assertIsNone(up['question'])
        self.assertIsNone(up['answer'])
        self.assertFalse(down['positive'])
        self.assertEqual(down['question'], 'What versions of PowerSC?')
        self.assertEqual(down['categories'], ['Inaccurate'])
        neg = self.client.get('/api/feedback?negative=1').get_json()['feedback']
        self.assertEqual([f['id'] for f in neg], [down['id']])

    def test_feedback_requires_positive_flag(self):
        self.assertEqual(self.client.post('/api/feedback', json={'text': 'x'}).status_code, 400)

    def test_feedback_counts_appear_in_metrics(self):
        self.client.post('/api/generate', json={'prompt': 'E980 withdrawn'})
        self.client.post('/api/feedback', json={'positive': True})
        self.client.post('/api/feedback', json={'positive': False, 'question': 'q'})
        day = self.client.get('/api/metrics').get_json()['daily'][0]
        self.assertEqual((day['positive'], day['negative']), (1, 1))

    def test_unwritable_data_dir_does_not_break_answers(self):
        blocker = os.path.join(self.tmp.name, 'blocker')
        open(blocker, 'w').close()
        os.environ['SA_DATA_DIR'] = os.path.join(blocker, 'sub')  # a file is in the way, so the dir cannot be made
        r = self.client.post('/api/generate', json={'prompt': 'E980 withdrawn'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()['query_type'], 'table_lookup')


class _InlineThread:
    """Runs the target at start() so the test does not wait on a real thread."""
    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


class SlackTest(unittest.TestCase):
    NEGATIVE = {'positive': False, 'question': 'What <versions>?', 'answer': 'Two', 'text': 'missed 2.1',
                'categories': ['Wrong answer'], 'method': 'full_rag_generation'}

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {'SLACK_WEBHOOK_URL': 'https://hooks.example/x',
                                                'SA_PUBLIC_URL': 'http://host:8400/'})
        self.env.start()
        self.thread = mock.patch.object(usage_metrics.threading, 'Thread', _InlineThread)
        self.thread.start()

    def tearDown(self):
        self.thread.stop()
        self.env.stop()

    def test_thumbs_down_is_posted_with_context_and_link(self):
        with mock.patch.object(usage_metrics.requests, 'post') as post:
            post.return_value.status_code = 200
            usage_metrics.notify_slack(self.NEGATIVE)
        url = post.call_args.args[0]
        text = post.call_args.kwargs['json']['text']
        self.assertEqual(url, 'https://hooks.example/x')
        self.assertIn('What &lt;versions&gt;?', text)      # Slack markup is escaped
        self.assertIn('Wrong answer', text)
        self.assertIn('missed 2.1', text)
        self.assertIn('<http://host:8400/#/feedback|Open the Feedback page>', text)

    def test_thumbs_up_and_missing_webhook_post_nothing(self):
        with mock.patch.object(usage_metrics.requests, 'post') as post:
            usage_metrics.notify_slack({'positive': True})
            with mock.patch.dict(os.environ, {'SLACK_WEBHOOK_URL': ''}):
                usage_metrics.notify_slack(self.NEGATIVE)
        post.assert_not_called()

    def test_slack_failure_is_swallowed(self):
        with mock.patch.object(usage_metrics.requests, 'post', side_effect=OSError('no route')):
            usage_metrics.notify_slack(self.NEGATIVE)  # must not raise


if __name__ == '__main__':
    unittest.main()
