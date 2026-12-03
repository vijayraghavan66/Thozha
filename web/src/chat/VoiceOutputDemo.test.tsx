import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { WebApiError } from '../api/errors';
import { VoiceOutputDemo } from './VoiceOutputDemo';

const NativeURL = globalThis.URL;

class MockURL extends NativeURL {
  static createObjectURL = vi.fn(() => 'blob:voice-output');
  static revokeObjectURL = vi.fn();
}

class MockAudio {
  static instances: MockAudio[] = [];
  src: string;
  currentTime = 0;
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  play = vi.fn().mockResolvedValue(undefined);
  pause = vi.fn();
  load = vi.fn();

  constructor(src: string) {
    this.src = src;
    MockAudio.instances.push(this);
  }

  removeAttribute(name: string) {
    if (name === 'src') this.src = '';
  }
}

beforeEach(() => {
  MockAudio.instances = [];
  MockURL.createObjectURL.mockClear();
  MockURL.revokeObjectURL.mockClear();
  vi.stubGlobal('Audio', MockAudio);
  vi.stubGlobal('URL', MockURL);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('assistant voice output', () => {
  it('only synthesizes and plays after the user asks, then revokes the WAV URL', async () => {
    const user = userEvent.setup();
    const synthesize = vi.fn().mockResolvedValue(new Blob([new Uint8Array([1, 2])], { type: 'audio/wav' }));
    render(<VoiceOutputDemo text="A completed answer." synthesize={synthesize} />);

    expect(synthesize).not.toHaveBeenCalled();
    expect(MockAudio.instances).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: 'Listen to response' }));

    await waitFor(() => expect(synthesize).toHaveBeenCalledOnce());
    expect(synthesize.mock.calls[0][0]).toBe('A completed answer.');
    expect(synthesize.mock.calls[0][1]).toBeInstanceOf(AbortSignal);
    expect(MockAudio.instances).toHaveLength(1);
    expect(MockAudio.instances[0].play).toHaveBeenCalledOnce();
    expect(await screen.findByRole('status')).toHaveTextContent('Playing generated speech');

    MockAudio.instances[0].onended?.();
    expect(await screen.findByRole('status')).toHaveTextContent('Speech playback completed');
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:voice-output');
  });

  it('aborts an in-flight synthesis on Stop without constructing or playing audio', async () => {
    const user = userEvent.setup();
    let signal: AbortSignal | undefined;
    const synthesize = vi.fn((_text: string, requestSignal?: AbortSignal) => {
      signal = requestSignal;
      return new Promise<Blob>((_resolve, reject) => {
        signal?.addEventListener('abort', () => reject(signal?.reason), { once: true });
      });
    });
    render(<VoiceOutputDemo text="A response that is still being synthesized." synthesize={synthesize} />);
    await user.click(screen.getByRole('button', { name: 'Listen to response' }));
    await waitFor(() => expect(synthesize).toHaveBeenCalledOnce());

    await user.click(screen.getByRole('button', { name: 'Stop voice output' }));
    expect(signal?.aborted).toBe(true);
    expect(MockAudio.instances).toHaveLength(0);
    expect(await screen.findByRole('status')).toHaveTextContent('Speech playback stopped');
  });

  it('stops the current audio and revokes its object URL', async () => {
    const user = userEvent.setup();
    const synthesize = vi.fn().mockResolvedValue(new Blob([new Uint8Array([7])], { type: 'audio/wav' }));
    render(<VoiceOutputDemo text="A response." synthesize={synthesize} />);
    await user.click(screen.getByRole('button', { name: 'Listen to response' }));
    await screen.findByRole('button', { name: 'Stop voice output' });
    const audio = MockAudio.instances[0];

    await user.click(screen.getByRole('button', { name: 'Stop voice output' }));

    expect(audio.pause).toHaveBeenCalledOnce();
    expect(audio.src).toBe('');
    expect(audio.load).toHaveBeenCalledOnce();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:voice-output');
  });

  it('shows backend failures without autoplaying or speaking fallback audio', async () => {
    const user = userEvent.setup();
    const synthesize = vi.fn().mockRejectedValue(new WebApiError('http', 501));
    render(<VoiceOutputDemo text="A response." synthesize={synthesize} />);

    await user.click(screen.getByRole('button', { name: 'Listen to response' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Voice output is not configured on this host.'
    );
    expect(MockAudio.instances).toHaveLength(0);
  });
});
