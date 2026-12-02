import { useEffect, useRef, useState } from 'react';
import { field, muted, outline } from '../components/styles';

type Backend = 'piper' | 'kokoro';
type PreviewState = 'idle' | 'speaking' | 'ready' | 'stopped';

/** Silent protocol preview only. It deliberately never constructs an audio player. */
export function VoiceOutputDemo({ text }: { text: string }) {
  const [backend, setBackend] = useState<Backend>('piper');
  const [state, setState] = useState<PreviewState>('idle');
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  function togglePreview() {
    window.clearTimeout(timer.current);
    if (state === 'speaking') {
      setState('stopped');
      return;
    }
    if (!text.trim()) return;
    setState('speaking');
    timer.current = window.setTimeout(() => setState('ready'), 700);
  }

  return (
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <label className="flex items-center gap-2 text-[11px]">
        <span className={muted}>Silent speech backend</span>
        <select
          aria-label="Silent speech backend"
          className={`${field} !w-auto !py-1`}
          value={backend}
          onChange={event => setBackend(event.target.value as Backend)}
          disabled={state === 'speaking'}
        >
          <option value="piper">Piper · mock</option>
          <option value="kokoro">Kokoro · mock</option>
        </select>
      </label>
      <button
        type="button"
        className={`${outline} !px-2 !py-1 text-[11px]`}
        aria-label={state === 'speaking' ? 'Stop silent speech preview' : 'Preview speech response silently'}
        onClick={togglePreview}
        disabled={!text.trim()}
      >
        {state === 'speaking' ? 'Stop preview' : 'Preview silently'}
      </button>
      {state !== 'idle' && (
        <span role="status" className={`text-[11px] ${muted}`}>
          {state === 'speaking'
            ? `Simulating ${backend} output; no audio is played.`
            : state === 'ready'
              ? `${backend} preview completed silently.`
              : 'Speech preview stopped; no audio was played.'}
        </span>
      )}
    </div>
  );
}
