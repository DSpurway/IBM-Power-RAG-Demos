import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  buildFeedbackPayload,
  buildRequestBody,
  escapeHtml,
  mapResponse,
} from './responseMapper.js';

const types = (items) =>
  items.map((i) => i.user_defined?.user_defined_type || i.response_type);

test('escapeHtml escapes angle brackets and ampersands', () => {
  assert.equal(escapeHtml('a <b> & c'), 'a &lt;b&gt; &amp; c');
});

test('plain RAG answer: text, sources (with source link), meta', () => {
  const items = mapResponse(
    {
      query_type: 'rag',
      content: 'The E1080 supports up to 64 TB.',
      source_url: 'https://www.ibm.com/docs/en/announcements/x',
      source_filename: 'x',
      chunks_used: [
        { text: 'chunk', score: 0.91, metadata: { section: 'Memory' } },
      ],
      ai_services_used: ['opensearch', 'llm'],
      processing_method: 'full_rag_generation',
    },
    'q',
  );
  assert.deepEqual(types(items), ['text', 'sources', 'meta']);
  assert.equal(items[1].user_defined.chunks[0].section, 'Memory');
  assert.equal(
    items[1].user_defined.source_url,
    'https://www.ibm.com/docs/en/announcements/x',
  );
});

test('lifecycle answer from table lookup includes the table, no chunks', () => {
  const items = mapResponse(
    {
      query_type: 'lifecycle',
      content: '**Withdrawn:** 2026-01-01',
      table_data: '| a | b |',
      source_url: 'https://example/x',
      processing_method: 'hybrid_table_lookup',
    },
    'q',
  );
  assert.deepEqual(types(items), ['text', 'lifecycle_table', 'sources', 'meta']);
});

test('broad answer links back to the learning app and the announcement letters', () => {
  const items = mapResponse(
    {
      query_type: 'learning_rag',
      content: 'PowerVM is built into the firmware.',
      learning_links: [
        { title: 'There Is No Layer Beneath', world: 'PowerVM', url: 'https://learn/world/powervm' },
      ],
      announcement_links: [{ title: 'AD26-1150 - E1180', url: 'https://ibm/AD26-1150' }],
      chunks_used: [
        { text: 'chunk', metadata: { section_title: 'There Is No Layer Beneath - fact', source: 'https://learn/world/powervm' } },
      ],
      processing_method: 'learning_rag',
    },
    'q',
  );
  assert.deepEqual(types(items), ['text', 'learning_links', 'sources', 'meta']);
  assert.equal(items[1].user_defined.learning[0].url, 'https://learn/world/powervm');
  assert.equal(items[1].user_defined.announcements[0].title, 'AD26-1150 - E1180');
  assert.equal(items[2].user_defined.chunks[0].section, 'There Is No Layer Beneath - fact');
});

test('clarification response carries prompt, parameter name and options', () => {
  const options = [{ value: '9242-21B', label: '9242-21B' }];
  const items = mapResponse(
    {
      query_type: 'mtm_clarification_needed',
      content: 'Which model?',
      clarification_options: options,
    },
    'when is S1112 withdrawn',
  );
  assert.deepEqual(types(items), ['text', 'clarification']);
  assert.equal(items[1].user_defined.param, 'server_mtm');
  assert.equal(items[1].user_defined.prompt, 'when is S1112 withdrawn');
  assert.deepEqual(items[1].user_defined.options, options);
});

test('performance server and cores clarification send the expected parameters', () => {
  const serverOptions = [{ value: '8231-E2B', label: '710 (8231-E2B)' }];
  const serverItems = mapResponse(
    {
      query_type: 'perf_server_clarification_needed',
      content: 'Which server?',
      clarification_options: serverOptions,
    },
    'rperf of 710',
  );
  assert.equal(serverItems[1].user_defined.param, 'server_mtm');

  const coresOptions = [{ label: '24 cores', cores: 24, ghz: '3.8' }];
  const coresItems = mapResponse(
    {
      query_type: 'perf_cores_clarification_needed',
      content: 'Which configuration?',
      clarification_options: coresOptions,
    },
    'compare S924 to S1124',
  );
  assert.equal(coresItems[1].user_defined.param, 'cores');
});

test('feature lookup yields a features block, not the answer text', () => {
  const items = mapResponse(
    {
      query_type: 'activation_lookup',
      server_model: 'S1022',
      features: [{ feature_code: 'EPUB', description: 'Proc activation' }],
    },
    'q',
  );
  assert.deepEqual(types(items), ['text', 'features']);
  assert.match(items[0].text, /Found 1 feature\(s\) for S1022/);
});

test('answers are HTML-escaped', () => {
  const [text] = mapResponse({ content: 'up to <4 GHz>' }, 'q');
  assert.equal(text.text, 'up to &lt;4 GHz&gt;');
});

test('buildRequestBody re-sends the original prompt with the clarification choice', () => {
  assert.deepEqual(buildRequestBody('hello', null), {
    collection_name: 'sales_manuals',
    prompt: 'hello',
    top_k: 3,
  });
  assert.deepEqual(
    buildRequestBody('9242-21B', {
      prompt: 'when is S1112 withdrawn',
      param: 'server_mtm',
      value: '9242-21B',
    }),
    {
      collection_name: 'sales_manuals',
      prompt: 'when is S1112 withdrawn',
      top_k: 3,
      server_mtm: '9242-21B',
    },
  );
});

test('earlier clarification choices are re-sent with the next one', () => {
  const items = mapResponse(
    {
      query_type: 'lifecycle_clarification_needed',
      content: 'Which date?',
      clarification_options: [{ value: 'withdrawn', label: 'Withdrawal' }],
      resolved: { server_mtm: '9009-42G' },
    },
    'S924 lifecycle',
  );
  const { prompt, param, resolved } = items[1].user_defined;
  assert.deepEqual(
    buildRequestBody('Withdrawal', { prompt, param, value: 'withdrawn', resolved }),
    {
      collection_name: 'sales_manuals',
      prompt: 'S924 lifecycle',
      top_k: 3,
      server_mtm: '9009-42G',
      lifecycle_field: 'withdrawn',
    },
  );
});

test('server pick, then upgrade kind, re-send the original question with both choices', () => {
  const serverItems = mapResponse(
    {
      query_type: 'server_clarification_needed',
      content: 'Which Power10 model do you mean?',
      clarification_options: [{ value: 'E1080', label: 'IBM Power E1080 (9080-HEX)' }],
      resolved: {},
    },
    'Can we still upgrade Power10?',
  );
  const first = serverItems[1].user_defined;
  assert.equal(first.param, 'server_model');

  const kindItems = mapResponse(
    {
      query_type: 'upgrade_clarification_needed',
      content: 'What do you want to upgrade?',
      clarification_options: [{ value: 'physical', label: 'Add processors or memory' }],
      resolved: { server_model: 'E1080' },
    },
    first.prompt,
  );
  const { prompt, param, resolved } = kindItems[1].user_defined;
  assert.equal(param, 'upgrade_kind');
  assert.deepEqual(
    buildRequestBody('Add processors or memory', { prompt, param, value: 'physical', resolved }),
    {
      collection_name: 'sales_manuals',
      prompt: 'Can we still upgrade Power10?',
      top_k: 3,
      server_model: 'E1080',
      upgrade_kind: 'physical',
    },
  );
});

test('software product pick list sends the Program Number as product_id', () => {
  const items = mapResponse(
    {
      query_type: 'pid_clarification_needed',
      content: 'Which product?',
      clarification_options: [
        { value: '5765-H39', label: 'IBM PowerHA SystemMirror for AIX Standard Edition 7.2.10 (5765-H39)' },
      ],
      resolved: {},
    },
    'Can I move PowerHA to another server?',
  );
  const { prompt, param, resolved } = items[1].user_defined;
  assert.equal(param, 'product_id');

  assert.deepEqual(
    buildRequestBody('PowerHA', { prompt, param, value: '5765-H39', resolved }),
    {
      collection_name: 'sales_manuals',
      prompt: 'Can I move PowerHA to another server?',
      top_k: 3,
      product_id: '5765-H39',
    },
  );
});

test('answers carry a feedback id; clarification questions do not', () => {
  const [text] = mapResponse({ content: 'answer' }, 'q');
  assert.equal(text.message_item_options.feedback.is_on, true);
  const clar = mapResponse(
    { query_type: 'pid_clarification_needed', clarification_options: [{ value: 'x', label: 'x' }] },
    'q',
  );
  assert.equal(clar[0].message_item_options, undefined);
});

test('a submitted thumbs-down carries the question and answer; a thumbs-up carries the flag', () => {
  const [text] = mapResponse(
    { content: 'Two versions', query_type: 'rag', processing_method: 'full_rag_generation' },
    'What versions of PowerSC are there?',
  );
  const event = {
    interactionType: 'submitted',
    isPositive: false,
    text: 'missed 2.1',
    categories: ['Wrong answer'],
    messageItem: text,
  };
  assert.deepEqual(buildFeedbackPayload(event), {
    positive: false,
    text: 'missed 2.1',
    categories: ['Wrong answer'],
    question: 'What versions of PowerSC are there?',
    answer: 'Two versions',
    query_type: 'rag',
    method: 'full_rag_generation',
  });
  assert.equal(buildFeedbackPayload({ ...event, interactionType: 'detailsOpened' }), null);
  assert.equal(buildFeedbackPayload({ ...event, isPositive: true }).positive, true);
});
