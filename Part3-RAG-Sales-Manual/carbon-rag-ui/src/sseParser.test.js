import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createSseParser } from './sseParser.js';

function collect() {
  const events = [];
  return { events, push: createSseParser((kind, data) => events.push([kind, data])) };
}

test('parses complete events', () => {
  const { events, push } = collect();
  push('event: progress\ndata: {"text":"Searching"}\n\nevent: final\ndata: {"status":200}\n\n');
  assert.deepEqual(events, [
    ['progress', { text: 'Searching' }],
    ['final', { status: 200 }],
  ]);
});

test('joins an event split across network chunks', () => {
  const { events, push } = collect();
  push('event: answer_delta\nda');
  push('ta: {"text":"Hel');
  assert.equal(events.length, 0);
  push('lo"}\n');
  push('\n');
  assert.deepEqual(events, [['answer_delta', { text: 'Hello' }]]);
});

test('ignores keep-alive comments and malformed data', () => {
  const { events, push } = collect();
  push(': keep-alive\n\nevent: progress\ndata: {oops\n\nevent: progress\ndata: {"text":"ok"}\n\n');
  assert.deepEqual(events, [['progress', { text: 'ok' }]]);
});

test('accepts CRLF line endings', () => {
  const { events, push } = collect();
  push('event: final\r\ndata: {"status":404}\r\n\r\n');
  assert.deepEqual(events, [['final', { status: 404 }]]);
});

test('keeps non-ASCII text intact', () => {
  const { events, push } = collect();
  push('event: answer_delta\ndata: {"text":"4 TB \\u2013 caf\u00e9"}\n\n');
  assert.deepEqual(events, [['answer_delta', { text: '4 TB \u2013 caf\u00e9' }]]);
});
