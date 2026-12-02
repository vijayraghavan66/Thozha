import { useEffect, useRef, useState } from 'react';

export const voiceDemoTranscript = 'Help me plan the next steps for this project.';

export function VoiceInputDemo({
  disabled,
  onTranscript,
}: {
  disabled: boolean;
  onTranscript: (transcript: string) => void;
}) {
  const [state, setState] = useState<'idle' | 'listening' | 'transcribing' | 'ready'>('idle');
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  function run() {
    window.clearTimeout(timer.current);
    if (state === 'listening' || state === 'transcribing') {
      setState('idle');
      return;
    }
    setState('listening');
    timer.current = window.setTimeout(() => {
      setState('transcribing');
      timer.current = window.setTimeout(() => {
        onTranscript(voiceDemoTranscript);
        setState('ready');
      }, 650);
    }, 650);
  }

  return (
    <>
      <button
        type="button"
        className="th-composer-attach"
        aria-label={
          state === 'listening' || state === 'transcribing'
            ? 'Cancel voice demo'
            : 'Start voice input demo'
        }
        title="Voice input demo · simulated events only · no microphone access"
        disabled={disabled}
        onClick={run}
      >
        {state === 'listening' ? '◉' : '♫'}
      </button>
      {state !== 'idle' && (
        <span role="status" className="sr-only">
          {state === 'listening'
            ? 'Voice demo listening. No microphone is accessed.'
            : state === 'transcribing'
              ? 'Voice demo transcribing simulated speech.'
              : 'Voice demo transcript added to the draft.'}
        </span>
      )}
    </>
  );
}
