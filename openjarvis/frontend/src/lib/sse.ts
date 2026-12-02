import type { ResearchEvent, SSEEvent } from '../types';
import { getBase, authHeaders } from './api';

export interface ChatRequest {
  model: string;
  messages: Array<{ role: string; content: string }>;
  stream: true;
  temperature?: number;
  max_tokens?: number;
}

function nextLine(
  buffer: string,
  eof: boolean,
): { line: string; rest: string } | null {
  for (let index = 0; index < buffer.length; index += 1) {
    const character = buffer[index];
    if (character === '\n') {
      const hasCR = index > 0 && buffer[index - 1] === '\r';
      const lineEnd = hasCR ? index - 1 : index;
      const start = hasCR ? index + 1 : index + 1;
      return { line: buffer.slice(0, lineEnd), rest: buffer.slice(start) };
    }
    if (character === '\r') {
      if (index + 1 === buffer.length && !eof) return null;
      const hasLF = buffer[index + 1] === '\n';
      return {
        line: buffer.slice(0, index),
        rest: buffer.slice(index + (hasLF ? 2 : 1)),
      };
    }
  }
  return eof && buffer.length > 0 ? { line: buffer, rest: '' } : null;
}

/** Parse SSE framing across arbitrary network chunk boundaries. */
export async function* parseSSE(
  body: ReadableStream<Uint8Array>,
): AsyncGenerator<SSEEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let eventName: string | undefined;
  let dataLines: string[] = [];
  let finished = false;

  const dispatch = (): SSEEvent | undefined => {
    if (dataLines.length === 0) {
      eventName = undefined;
      return undefined;
    }
    const event = { event: eventName, data: dataLines.join('\n') };
    eventName = undefined;
    dataLines = [];
    return event;
  };

  const consume = (line: string): SSEEvent | undefined => {
    if (line === '') return dispatch();
    if (line.startsWith(':')) return undefined;
    const separator = line.indexOf(':');
    const field = separator < 0 ? line : line.slice(0, separator);
    let value = separator < 0 ? '' : line.slice(separator + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event') eventName = value || undefined;
    else if (field === 'data') dataLines.push(value);
    return undefined;
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
      if (done) finished = true;
      if (buffer.startsWith('\uFEFF')) buffer = buffer.slice(1);

      while (true) {
        const parsed = nextLine(buffer, done);
        if (!parsed) break;
        buffer = parsed.rest;
        const event = consume(parsed.line);
        if (event) yield event;
      }
      if (done) {
        const event = dispatch();
        if (event) yield event;
        return;
      }
    }
  } finally {
    if (!finished) {
      try {
        await reader.cancel();
      } catch {
        // The request may already have been aborted by its caller.
      }
    }
    reader.releaseLock();
  }
}

export async function* streamChat(
  request: ChatRequest,
  signal?: AbortSignal,
): AsyncGenerator<SSEEvent> {
  const base = getBase();
  const response = await fetch(`${base}/v1/chat/completions`, {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(request),
    signal,
  });

  if (!response.ok) {
    throw new Error(`Chat request failed: ${response.status}`);
  }

  if (!response.body) throw new Error('Chat response did not include a stream body.');
  for await (const event of parseSSE(response.body)) {
    if (event.data === '[DONE]') return;
    yield event;
  }
}

export async function* streamResearch(
  query: string,
  model?: string,
  signal?: AbortSignal,
): AsyncGenerator<ResearchEvent> {
  // /api/research is mounted at the server root — strip any trailing /v1
  // from the base so configurations like "http://host:8000/v1" still resolve.
  const base = getBase().replace(/\/v1\/?$/, '');
  const response = await fetch(`${base}/api/research`, {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ query, ...(model ? { model } : {}) }),
    signal,
  });

  if (!response.ok) {
    throw new Error(`Research request failed: ${response.status}`);
  }

  if (!response.body) throw new Error('Research response did not include a stream body.');
  for await (const event of parseSSE(response.body)) {
    if (event.data === '[DONE]') return;
    try {
      const parsed = JSON.parse(event.data) as ResearchEvent;
      yield parsed;
      if (parsed.type === 'done') return;
    } catch {
      // Skip malformed events; later valid events can still complete the stream.
    }
  }
}
