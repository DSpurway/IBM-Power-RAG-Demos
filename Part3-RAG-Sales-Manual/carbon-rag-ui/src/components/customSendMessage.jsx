import { UserType } from '@carbon/ai-chat';
import { buildRequestBody, escapeHtml, mapResponse } from '../responseMapper.js';
import { createSseParser } from '../sseParser.js';

const RESPONSE_USER_PROFILE = {
  id: 'assistant',
  nickname: 'Sales Manual Assistant',
  user_type: UserType.BOT,
};

// Id of the streamed answer text, so the final response replaces it instead of adding a second item.
// A second LLM attempt (after the answer guard rejects the first) streams into 'answer-1', 'answer-2', ...
const ANSWER_ID = 'answer';

// When the user picks a clarification option we show their choice as a normal chat
// message, but the backend needs the ORIGINAL question plus the chosen value.
let pendingClarification = null;

export function sendClarification(instance, { prompt, param, value, label, resolved }) {
  pendingClarification = { prompt, param, value, resolved };
  return instance.send(label || value);
}

function botMessage(generic) {
  return {
    output: { generic },
    message_options: { response_user_profile: RESPONSE_USER_PROFILE },
  };
}

function errorText(err, status) {
  if (status === 429) return 'The server is busy. Please try again shortly.';
  if (status >= 500) {
    return 'The Sales Manual service hit an error. Please try again, or contact the administrator if it persists.';
  }
  return `Could not reach the Sales Manual service (${err.message}).`;
}

function errorItems(err, status) {
  return [{ response_type: 'text', text: errorText(err, status) }];
}

// The backend answers a question it cannot resolve (for example no server named) with a 400 and a
// readable message; show that rather than a generic connection error.
function itemsFromFinal({ status, body }, prompt) {
  if (status < 400 || (status === 400 && body?.content)) return mapResponse(body, prompt);
  const err = new Error(`HTTP ${status}`);
  return errorItems(err, status);
}

/**
 * POST /api/generate/stream and show the answer as it is produced: what the assistant is doing ("Searching the
 * Sales Manual", "Ranking the most relevant passages") as reasoning steps above the answer, then the answer text as
 * the model writes it. The last event carries the checked answer, which replaces the streamed text. Questions
 * answered without the model (lifecycle tables and so on) send only that last event and are shown as one message.
 */
async function streamAnswer(request, body, options, instance, stopLoading) {
  const meta = { response_id: `resp-${Date.now()}`, request_id: request.id };
  const steps = [];
  let started = false; // a chunk has been sent, so the response must end with a final_response
  let finalEvent = null;
  let attempt = 0; // which LLM attempt is streaming into the answer item
  let hasText = false; // the current attempt has streamed some text
  let queue = Promise.resolve(); // chunks must reach the chat in the order they arrived
  const send = (chunk) => {
    queue = queue.then(() => instance.messaging.addMessageChunk(chunk));
  };
  const answerId = () => (attempt === 0 ? ANSWER_ID : `${ANSWER_ID}-${attempt}`);
  const answerItem = (text) => ({
    response_type: 'text',
    text,
    streaming_metadata: { id: answerId() },
  });
  const begin = () => {
    if (!started) {
      started = true;
      stopLoading();
    }
  };

  const onEvent = (kind, data) => {
    if (kind === 'progress') {
      begin();
      steps.push({ title: data.text, open_state: 'default' });
      send({
        streaming_metadata: meta,
        partial_item: answerItem(''),
        partial_response: {
          message_options: {
            response_user_profile: RESPONSE_USER_PROFILE,
            reasoning: { steps: steps.map((s) => ({ ...s })) },
          },
        },
      });
    } else if (kind === 'answer_reset') {
      // Sent before every LLM call. Only a retry that follows streamed text needs a clean item: complete_item ends
      // an item for good (later partial chunks would stay hidden), so the discarded text is closed off empty and the
      // next attempt streams into a new item.
      if (hasText) {
        send({ streaming_metadata: meta, complete_item: answerItem('') });
        attempt += 1;
        hasText = false;
      }
    } else if (kind === 'answer_delta') {
      begin();
      hasText = true;
      send({ streaming_metadata: meta, partial_item: answerItem(escapeHtml(data.text)) });
    } else if (kind === 'final') {
      finalEvent = data;
    }
  };

  const res = await fetch('/api/generate/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: options?.signal,
  });
  if (!res.ok || !res.body) {
    const err = new Error(`HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  const push = createSseParser(onEvent);
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    push(decoder.decode(value, { stream: true }));
  }
  await queue;

  const items = finalEvent
    ? itemsFromFinal(finalEvent, body.prompt)
    : errorItems(new Error('The answer ended early'), 500);
  stopLoading();
  if (!started) {
    await instance.messaging.addMessage(botMessage(items));
    return;
  }
  if (items[0]?.response_type === 'text') items[0] = { ...items[0], streaming_metadata: { id: answerId() } };
  await instance.messaging.addMessageChunk({
    final_response: {
      id: meta.response_id,
      request_id: request.id,
      output: { generic: items },
      message_options: {
        response_user_profile: RESPONSE_USER_PROFILE,
        reasoning: { steps, open_state: 'close' },
      },
    },
  });
}

export async function customSendMessage(request, options, instance) {
  const text = (request.input?.text || '').trim();
  if (!text) return;

  const pending = pendingClarification;
  pendingClarification = null;
  const body = buildRequestBody(text, pending);

  let loading = true;
  instance.updateIsMessageLoadingCounter('increase');
  const stopLoading = () => {
    if (loading) {
      loading = false;
      instance.updateIsMessageLoadingCounter('decrease');
    }
  };

  try {
    await streamAnswer(request, body, options, instance, stopLoading);
  } catch (err) {
    stopLoading();
    if (err.name === 'AbortError') return;
    await instance.messaging.addMessage(botMessage(errorItems(err, err.status)));
  } finally {
    stopLoading();
  }
}
