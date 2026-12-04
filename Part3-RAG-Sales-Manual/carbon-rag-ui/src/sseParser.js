// Incremental parser for the server-sent events sent by POST /api/generate/stream.
// No DOM or React here, so it can be unit tested with `node --test`.

/**
 * Returns push(text): feed it the text of each network chunk; onEvent(kind, data) is called once for every
 * complete event ("event: kind" + "data: {json}" + blank line). Comment lines (": keep-alive") are ignored, and
 * so is an event whose data is not valid JSON.
 */
export function createSseParser(onEvent) {
  let buffer = '';
  return function push(text) {
    buffer += text;
    let end;
    while ((end = buffer.search(/\r?\n\r?\n/)) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end).replace(/^\r?\n\r?\n/, '');
      let kind = 'message';
      const data = [];
      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith(':')) continue;
        if (line.startsWith('event:')) kind = line.slice(6).trim();
        else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
      }
      if (data.length === 0) continue;
      try {
        onEvent(kind, JSON.parse(data.join('\n')));
      } catch {
        // A malformed event is skipped; the final event still carries the answer.
      }
    }
  };
}
