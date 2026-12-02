import { describe, expect, it, vi } from 'vitest';
import { parseSSE, streamChat } from './sse';

function byteChunks(source: string): ReadableStream<Uint8Array> {
  const bytes = new TextEncoder().encode(source);
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  });
}

async function collect(stream: ReadableStream<Uint8Array>) {
  const events = [];
  for await (const event of parseSSE(stream)) events.push(event);
  return events;
}

describe('SSE parser', () => {
  it('keeps event names and data across byte-level chunk boundaries', async () => {
    const events = await collect(
      byteChunks(
        ': heartbeat\r\nevent: tool_call_start\r\ndata: {"tool":"browser","label":"café 🧭"}\r\n\r\nevent: message\r\ndata: first\r\ndata: second\r\n\r\n',
      ),
    );

    expect(events).toEqual([
      { event: 'tool_call_start', data: '{"tool":"browser","label":"café 🧭"}' },
      { event: 'message', data: 'first\nsecond' },
    ]);
  });

  it('flushes a final event without a trailing blank line', async () => {
    expect(await collect(byteChunks('event: done\ndata: [DONE]'))).toEqual([
      { event: 'done', data: '[DONE]' },
    ]);
  });

  it('preserves event names through streamChat and stops at DONE', async () => {
    const body = byteChunks(
      'event: agent_turn_start\ndata: {}\n\nevent: inference_start\ndata: {}\n\ndata: [DONE]\n\n',
    );
    const fetchMock = vi.fn(async () => new Response(body, { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    try {
      const events = [];
      for await (const event of streamChat({
        model: 'fixture',
        messages: [{ role: 'user', content: 'hello' }],
        stream: true,
      })) events.push(event);

      expect(events.map((event) => event.event)).toEqual([
        'agent_turn_start',
        'inference_start',
      ]);
      expect(fetchMock).toHaveBeenCalledOnce();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
