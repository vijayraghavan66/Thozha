import { useEffect, useRef, useState } from 'react';
import { WebApiError, type WorkspaceApi } from '../api/client';
import { muted, outline } from '../components/styles';

type VoiceState = 'idle' | 'synthesizing' | 'playing' | 'completed' | 'stopped' | 'error';

type VoiceSession = {
  controller: AbortController;
  audio?: HTMLAudioElement;
  objectUrl?: string;
};

function releaseSession(session: VoiceSession) {
  session.controller.abort();
  if (session.audio) {
    session.audio.onended = null;
    session.audio.onerror = null;
    session.audio.pause();
    session.audio.currentTime = 0;
    session.audio.removeAttribute('src');
    session.audio.load();
  }
  if (session.objectUrl) {
    URL.revokeObjectURL(session.objectUrl);
    session.objectUrl = undefined;
  }
}

function errorMessage(error: unknown): string {
  if (error instanceof WebApiError && error.status === 501)
    return 'Voice output is not configured on this host.';
  if (error instanceof WebApiError && error.status === 413)
    return 'This response is too long to synthesize. Select a shorter response.';
  if (error instanceof WebApiError && error.status === 401)
    return 'Your Web session expired. Sign in again to use voice output.';
  return 'Voice output failed. Check the host speech backend and try again.';
}

/** Explicit, request-bound speech output for a completed assistant response. */
export function VoiceOutputDemo({
  text,
  synthesize,
}: {
  text: string;
  synthesize: WorkspaceApi['synthesizeSpeech'];
}) {
  const [state, setState] = useState<VoiceState>('idle');
  const [error, setError] = useState('');
  const session = useRef<VoiceSession | undefined>(undefined);

  useEffect(() => {
    return () => {
      const active = session.current;
      session.current = undefined;
      if (active) releaseSession(active);
    };
  }, []);

  async function start() {
    if (!text.trim()) return;
    const controller = new AbortController();
    const active: VoiceSession = { controller };
    session.current = active;
    setError('');
    setState('synthesizing');
    try {
      const audioBlob = await synthesize(text, controller.signal);
      if (controller.signal.aborted || session.current !== active) return;
      active.objectUrl = URL.createObjectURL(audioBlob);
      const audio = new Audio(active.objectUrl);
      active.audio = audio;
      audio.onended = () => {
        if (session.current !== active) return;
        releaseSession(active);
        session.current = undefined;
        setState('completed');
      };
      audio.onerror = () => {
        if (session.current !== active) return;
        releaseSession(active);
        session.current = undefined;
        setError('The synthesized audio could not be played.');
        setState('error');
      };
      setState('playing');
      await audio.play();
    } catch (cause) {
      if (controller.signal.aborted) return;
      releaseSession(active);
      if (session.current === active) session.current = undefined;
      setError(errorMessage(cause));
      setState('error');
    }
  }

  function stop() {
    const active = session.current;
    session.current = undefined;
    if (active) releaseSession(active);
    setError('');
    setState('stopped');
  }

  const active = state === 'synthesizing' || state === 'playing';
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2" aria-label="Voice output">
      <button
        type="button"
        className={`${outline} !px-2 !py-1 text-[11px]`}
        aria-label={active ? 'Stop voice output' : 'Listen to response'}
        onClick={active ? stop : () => void start()}
        disabled={!text.trim()}
      >
        {active ? 'Stop' : state === 'completed' ? 'Listen again' : 'Listen'}
      </button>
      {(state === 'synthesizing' || state === 'playing' || state === 'completed' || state === 'stopped') && (
        <span role="status" className={`text-[11px] ${muted}`}>
          {state === 'synthesizing'
            ? 'Generating speech…'
            : state === 'playing'
              ? 'Playing generated speech.'
              : state === 'completed'
                ? 'Speech playback completed.'
                : 'Speech playback stopped.'}
        </span>
      )}
      {state === 'error' && <span role="alert" className="text-[11px] text-red-300">{error}</span>}
    </div>
  );
}
