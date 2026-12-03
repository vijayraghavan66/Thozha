import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createWebApi, type WorkspaceApi } from '../api/client';
import { VoiceDictation } from './VoiceDictation';
import { voiceDictationLimits } from './voiceDictationConfig';

class MockMediaRecorder {
  static isTypeSupported = vi.fn((type: string) => type === 'audio/webm;codecs=opus');
  static latest: MockMediaRecorder | null = null;
  state: RecordingState = 'inactive';
  mimeType = 'audio/webm;codecs=opus';
  lastTimeslice: number | undefined;
  ondataavailable: ((event: BlobEvent) => void) | null = null;
  onstop: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  start = vi.fn((timeslice?: number) => {
    this.lastTimeslice = timeslice;
    this.state = 'recording';
  });
  stop = vi.fn(() => {
    this.state = 'inactive';
    this.ondataavailable?.({
      data: new Blob(['recorded test audio'], { type: 'audio/webm' }),
    } as BlobEvent);
    this.onstop?.(new Event('stop'));
  });

  emit(data: Blob) {
    this.ondataavailable?.({ data } as BlobEvent);
  }

  constructor(readonly stream: MediaStream) {
    MockMediaRecorder.latest = this;
  }
}

function setup(options: { getUserMedia?: ReturnType<typeof vi.fn>; fetcher?: typeof fetch } = {}) {
  const track = { stop: vi.fn() } as unknown as MediaStreamTrack;
  const stream = { getTracks: () => [track] } as unknown as MediaStream;
  const getUserMedia = options.getUserMedia ?? vi.fn().mockResolvedValue(stream);
  const fetcher = options.fetcher ?? vi.fn<typeof fetch>();
  const api = createWebApi(fetcher).authorized('test-csrf', vi.fn()) as WorkspaceApi;
  MockMediaRecorder.latest = null;
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } });
  vi.stubGlobal('MediaRecorder', MockMediaRecorder as unknown as typeof MediaRecorder);
  const onTranscript = vi.fn();
  const user = userEvent.setup();
  const view = render(<VoiceDictation api={api} disabled={false} onTranscript={onTranscript} />);
  return { api, fetcher, getUserMedia, onTranscript, stream, track, user, view };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('explicit voice dictation', () => {
  it('does not request microphone access before the user starts dictation', () => {
    const { fetcher, getUserMedia } = setup();
    expect(screen.getByRole('button', { name: 'Start voice dictation' })).toBeInTheDocument();
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('uploads only after Stop and inserts the final editable transcript', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(
        Response.json({ text: 'A real final transcript.', language: 'en', confidence: 0.93 })
      );
    const setTimeoutSpy = vi.spyOn(window, 'setTimeout');
    const clearTimeoutSpy = vi.spyOn(window, 'clearTimeout');
    const { getUserMedia, onTranscript, track, user } = setup({ fetcher });
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    expect(getUserMedia).toHaveBeenCalledExactlyOnceWith({ audio: true });
    expect(fetcher).not.toHaveBeenCalled();
    expect(await screen.findByText('Listening. Stop to transcribe your recording.')).toBeVisible();
    expect(MockMediaRecorder.latest?.lastTimeslice).toBe(voiceDictationLimits.timesliceMs);
    const durationTimerIndex = setTimeoutSpy.mock.calls.findIndex(
      ([, delay]) => delay === voiceDictationLimits.maxDurationMs
    );
    const durationTimer = setTimeoutSpy.mock.results[durationTimerIndex]?.value;

    await user.click(screen.getByRole('button', { name: 'Stop and transcribe' }));
    expect(
      await screen.findByText('Transcript added to the message. Review or edit it before sending.')
    ).toBeVisible();
    expect(onTranscript).toHaveBeenCalledExactlyOnceWith('A real final transcript.');
    expect(track.stop).toHaveBeenCalledOnce();
    expect(clearTimeoutSpy).toHaveBeenCalledWith(durationTimer);

    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe('/v1/web/speech/transcribe');
    expect(init).toMatchObject({ credentials: 'same-origin', mode: 'same-origin', method: 'POST' });
    const headers = new Headers(init?.headers);
    expect(headers.get('X-Thozha-CSRF')).toBe('test-csrf');
    expect(headers.has('Content-Type')).toBe(false);
    const body = init?.body as FormData;
    const file = body.get('file') as File;
    expect(file.name).toBe('dictation.webm');
    expect(file.type).toContain('audio/webm');
  });

  it('announces microphone permission denial without uploading audio', async () => {
    const getUserMedia = vi
      .fn()
      .mockRejectedValue(new DOMException('Permission denied', 'NotAllowedError'));
    const { fetcher, user } = setup({ getUserMedia });
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Microphone permission was denied. Allow access in browser settings, then try again.'
    );
    expect(fetcher).not.toHaveBeenCalled();
  });

  it.each([
    [501, 'Speech transcription is unavailable on this host. Try again later.'],
    [500, 'Could not transcribe this recording. Check the connection and try again.'],
  ])('announces backend status %i and does not create a transcript', async (status, message) => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(Response.json({ detail: 'Speech backend unavailable' }, { status }));
    const { onTranscript, user } = setup({ fetcher });
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    await screen.findByText('Listening. Stop to transcribe your recording.');
    await user.click(screen.getByRole('button', { name: 'Stop and transcribe' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(onTranscript).not.toHaveBeenCalled();
  });

  it('cancels a recording, stops its tracks, and never uploads it', async () => {
    const setTimeoutSpy = vi.spyOn(window, 'setTimeout');
    const clearTimeoutSpy = vi.spyOn(window, 'clearTimeout');
    const { fetcher, track, user } = setup();
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    await screen.findByText('Listening. Stop to transcribe your recording.');
    const durationTimerIndex = setTimeoutSpy.mock.calls.findIndex(
      ([, delay]) => delay === voiceDictationLimits.maxDurationMs
    );
    const durationTimer = setTimeoutSpy.mock.results[durationTimerIndex]?.value;
    const recorder = MockMediaRecorder.latest;
    await user.click(screen.getByRole('button', { name: 'Cancel dictation' }));
    expect(screen.getByRole('status')).toHaveTextContent(
      'Dictation cancelled. No transcript was added.'
    );
    expect(track.stop).toHaveBeenCalledOnce();
    expect(clearTimeoutSpy).toHaveBeenCalledWith(durationTimer);
    expect(recorder?.stop).toHaveBeenCalledOnce();
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('discards and stops capture when the byte budget is exceeded', async () => {
    const { fetcher, track, user } = setup();
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    await screen.findByText('Listening. Stop to transcribe your recording.');
    const recorder = MockMediaRecorder.latest;

    act(() => recorder?.emit({ size: voiceDictationLimits.maxBytes + 1 } as Blob));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Recording reached the 24 MiB limit. No audio was uploaded.'
    );
    expect(recorder?.stop).toHaveBeenCalledOnce();
    expect(track.stop).toHaveBeenCalledOnce();
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('discards at the maximum duration and clears the timer', async () => {
    vi.useFakeTimers();
    const { fetcher, track } = setup();
    fireEvent.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('Listening. Stop to transcribe your recording.')).toBeVisible();
    const recorder = MockMediaRecorder.latest;

    act(() => vi.advanceTimersByTime(voiceDictationLimits.maxDurationMs));

    expect(screen.getByRole('alert')).toHaveTextContent(
      'Recording reached the 60 second limit. No audio was uploaded.'
    );
    expect(recorder?.stop).toHaveBeenCalledOnce();
    expect(track.stop).toHaveBeenCalledOnce();
    expect(fetcher).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('stops a late permission grant after cancellation without starting a recorder', async () => {
    let grantPermission: ((stream: MediaStream) => void) | undefined;
    const permission = new Promise<MediaStream>(resolve => {
      grantPermission = resolve;
    });
    const getUserMedia = vi.fn(() => permission);
    const { fetcher, stream, track, user } = setup({ getUserMedia });
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    expect(await screen.findByText('Requesting microphone permission…')).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Cancel dictation' }));
    await act(async () => {
      grantPermission?.(stream);
      await permission;
    });

    expect(track.stop).toHaveBeenCalledOnce();
    expect(MockMediaRecorder.latest).toBeNull();
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('aborts the authenticated upload when cancelled while transcribing', async () => {
    let uploadSignal: AbortSignal | undefined;
    const fetcher = vi.fn<typeof fetch>().mockImplementation((_url, init) => {
      uploadSignal = init?.signal ?? undefined;
      return new Promise((_resolve, reject) => {
        uploadSignal?.addEventListener('abort', () =>
          reject(new DOMException('Aborted', 'AbortError'))
        );
      });
    });
    const { track, user } = setup({ fetcher });
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    await screen.findByText('Listening. Stop to transcribe your recording.');
    await user.click(screen.getByRole('button', { name: 'Stop and transcribe' }));
    await screen.findByText('Transcribing your recording…');
    await user.click(screen.getByRole('button', { name: 'Cancel dictation' }));
    expect(uploadSignal?.aborted).toBe(true);
    expect(track.stop).toHaveBeenCalledOnce();
  });

  it('stops the recorder and tracks when unmounted while listening', async () => {
    const setTimeoutSpy = vi.spyOn(window, 'setTimeout');
    const clearTimeoutSpy = vi.spyOn(window, 'clearTimeout');
    const { fetcher, track, user, view } = setup();
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    await screen.findByText('Listening. Stop to transcribe your recording.');
    const recorder = MockMediaRecorder.latest;
    const durationTimerIndex = setTimeoutSpy.mock.calls.findIndex(
      ([, delay]) => delay === voiceDictationLimits.maxDurationMs
    );
    const durationTimer = setTimeoutSpy.mock.results[durationTimerIndex]?.value;

    act(() => view.unmount());
    expect(recorder?.stop).toHaveBeenCalledOnce();
    expect(track.stop).toHaveBeenCalledOnce();
    expect(clearTimeoutSpy).toHaveBeenCalledWith(durationTimer);
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('cancels active capture when the composer becomes inactive during navigation', async () => {
    const { api, fetcher, track, user, view } = setup();
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    await screen.findByText('Listening. Stop to transcribe your recording.');
    const recorder = MockMediaRecorder.latest;

    view.rerender(<VoiceDictation api={api} disabled onTranscript={vi.fn()} />);
    expect(recorder?.stop).toHaveBeenCalledOnce();
    expect(track.stop).toHaveBeenCalledOnce();
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('aborts the active upload when unmounted', async () => {
    let uploadSignal: AbortSignal | undefined;
    const fetcher = vi.fn<typeof fetch>().mockImplementation((_url, init) => {
      uploadSignal = init?.signal ?? undefined;
      return new Promise((_resolve, reject) => {
        uploadSignal?.addEventListener('abort', () =>
          reject(new DOMException('Aborted', 'AbortError'))
        );
      });
    });
    const { track, user, view } = setup({ fetcher });
    await user.click(screen.getByRole('button', { name: 'Start voice dictation' }));
    await screen.findByText('Listening. Stop to transcribe your recording.');
    await user.click(screen.getByRole('button', { name: 'Stop and transcribe' }));
    await screen.findByText('Transcribing your recording…');

    act(() => view.unmount());
    expect(uploadSignal?.aborted).toBe(true);
    expect(track.stop).toHaveBeenCalledOnce();
  });
});
