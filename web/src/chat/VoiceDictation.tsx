import { useCallback, useEffect, useRef, useState } from 'react';
import { WebApiError, type WorkspaceApi } from '../api/client';
import { voiceDictationLimits } from './voiceDictationConfig';

type DictationState =
  | 'idle'
  | 'requesting'
  | 'listening'
  | 'processing'
  | 'ready'
  | 'cancelled'
  | 'permission-error'
  | 'unavailable'
  | 'error';

function stopTracks(stream: MediaStream | null) {
  stream?.getTracks().forEach(track => track.stop());
}

function audioFilename(mimeType: string) {
  const extension = mimeType.includes('ogg') ? 'ogg' : mimeType.includes('mp4') ? 'm4a' : 'webm';
  return `dictation.${extension}`;
}

export function VoiceDictation({
  api,
  disabled,
  onTranscript,
}: {
  api: WorkspaceApi;
  disabled: boolean;
  onTranscript: (transcript: string) => void;
}) {
  const [state, setState] = useState<DictationState>('idle');
  const [errorMessage, setErrorMessage] = useState('');
  const sequence = useRef(0);
  const mounted = useRef(false);
  const cancelled = useRef(false);
  const stopRequested = useRef(false);
  const streamRef = useRef<MediaStream | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const recordedBytes = useRef(0);
  const uploadRef = useRef<AbortController | null>(null);
  const durationTimer = useRef<number | undefined>(undefined);

  const clearDurationTimer = useCallback(() => {
    window.clearTimeout(durationTimer.current);
    durationTimer.current = undefined;
  }, []);

  const releaseMedia = useCallback(() => {
    clearDurationTimer();
    const recorder = recorderRef.current;
    recorderRef.current = null;
    if (recorder && recorder.state !== 'inactive') {
      try {
        recorder.stop();
      } catch {
        // The stream may already have stopped the recorder.
      }
    }
    stopTracks(streamRef.current);
    streamRef.current = null;
  }, [clearDurationTimer]);

  const discardCapture = useCallback(
    (message: string) => {
      sequence.current += 1;
      cancelled.current = true;
      stopRequested.current = false;
      releaseMedia();
      chunks.current = [];
      recordedBytes.current = 0;
      setErrorMessage(message);
      setState('error');
    },
    [releaseMedia]
  );

  const cancel = useCallback(() => {
    sequence.current += 1;
    cancelled.current = true;
    stopRequested.current = false;
    uploadRef.current?.abort();
    uploadRef.current = null;
    releaseMedia();
    chunks.current = [];
    recordedBytes.current = 0;
    if (mounted.current) setState('cancelled');
  }, [releaseMedia]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      sequence.current += 1;
      cancelled.current = true;
      stopRequested.current = false;
      uploadRef.current?.abort();
      uploadRef.current = null;
      releaseMedia();
      chunks.current = [];
      recordedBytes.current = 0;
    };
  }, [releaseMedia]);

  useEffect(() => {
    if (disabled && state !== 'idle' && state !== 'ready' && state !== 'cancelled') cancel();
  }, [cancel, disabled, state]);

  async function transcribe(run: number, audio: Blob, mimeType: string) {
    const controller = new AbortController();
    uploadRef.current = controller;
    if (mounted.current && run === sequence.current) setState('processing');
    try {
      const result = await api.transcribeSpeech(audio, audioFilename(mimeType), controller.signal);
      if (!mounted.current || run !== sequence.current || cancelled.current) return;
      onTranscript(result.text);
      setErrorMessage('');
      setState('ready');
    } catch (error) {
      if (!mounted.current || run !== sequence.current || cancelled.current) return;
      if (error instanceof WebApiError && (error.status === 501 || error.status === 503)) {
        setErrorMessage('Speech transcription is unavailable on this host. Try again later.');
        setState('unavailable');
      } else if (error instanceof WebApiError && (error.status === 401 || error.status === 403)) {
        setErrorMessage('Your session could not authorize speech transcription. Sign in again.');
        setState('error');
      } else if (error instanceof WebApiError && error.kind === 'timeout') {
        setErrorMessage('Speech transcription took too long. Try a shorter recording.');
        setState('error');
      } else {
        setErrorMessage('Could not transcribe this recording. Check the connection and try again.');
        setState('error');
      }
    } finally {
      if (uploadRef.current === controller) uploadRef.current = null;
    }
  }

  async function start() {
    if (disabled || ['requesting', 'listening', 'processing'].includes(state)) return;
    const run = ++sequence.current;
    cancelled.current = false;
    stopRequested.current = false;
    chunks.current = [];
    recordedBytes.current = 0;
    setErrorMessage('');
    setState('requesting');

    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setErrorMessage('Microphone dictation is not supported in this browser or connection.');
      setState('error');
      return;
    }

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      if (!mounted.current || run !== sequence.current || cancelled.current) return;
      const permissionDenied =
        error instanceof DOMException &&
        ['NotAllowedError', 'PermissionDeniedError', 'SecurityError'].includes(error.name);
      setErrorMessage(
        permissionDenied
          ? 'Microphone permission was denied. Allow access in browser settings, then try again.'
          : 'Could not access the microphone. Check that it is connected and try again.'
      );
      setState(permissionDenied ? 'permission-error' : 'error');
      return;
    }

    if (!mounted.current || run !== sequence.current || cancelled.current || disabled) {
      stopTracks(stream);
      return;
    }

    streamRef.current = stream;
    try {
      const supportedType =
        typeof MediaRecorder.isTypeSupported === 'function'
          ? ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/mp4'].find(type =>
              MediaRecorder.isTypeSupported(type)
            )
          : undefined;
      const recorder = supportedType
        ? new MediaRecorder(stream, { mimeType: supportedType })
        : new MediaRecorder(stream);
      recorderRef.current = recorder;
      recorder.ondataavailable = event => {
        if (!event.data.size || run !== sequence.current || cancelled.current) return;
        const nextBytes = recordedBytes.current + event.data.size;
        if (nextBytes > voiceDictationLimits.maxBytes) {
          discardCapture('Recording reached the 24 MiB limit. No audio was uploaded.');
          return;
        }
        recordedBytes.current = nextBytes;
        chunks.current.push(event.data);
      };
      recorder.onerror = () => {
        if (run !== sequence.current || cancelled.current) return;
        discardCapture('The browser could not record audio. Try again.');
      };
      recorder.onstop = () => {
        clearDurationTimer();
        if (recorderRef.current === recorder) recorderRef.current = null;
        stopTracks(stream);
        if (streamRef.current === stream) streamRef.current = null;
        if (!mounted.current || run !== sequence.current || cancelled.current) return;
        if (!stopRequested.current) {
          setErrorMessage(
            'Recording stopped before you requested transcription. No audio was uploaded.'
          );
          setState('error');
          return;
        }
        const mimeType = recorder.mimeType || supportedType || 'audio/webm';
        const audio = new Blob(chunks.current, { type: mimeType });
        chunks.current = [];
        if (!audio.size) {
          setErrorMessage('No audio was captured. Try recording again.');
          setState('error');
          return;
        }
        void transcribe(run, audio, mimeType);
      };
      recorder.start(voiceDictationLimits.timesliceMs);
      durationTimer.current = window.setTimeout(
        () => discardCapture('Recording reached the 60 second limit. No audio was uploaded.'),
        voiceDictationLimits.maxDurationMs
      );
      setState('listening');
    } catch {
      releaseMedia();
      setErrorMessage('Could not start audio recording. Try again.');
      setState('error');
    }
  }

  function stopAndTranscribe() {
    const recorder = recorderRef.current;
    if (!recorder || recorder.state === 'inactive') return;
    stopRequested.current = true;
    clearDurationTimer();
    setState('processing');
    try {
      recorder.stop();
    } catch {
      setErrorMessage('Could not finish the recording. Try again.');
      setState('error');
      releaseMedia();
    }
  }

  const active = state === 'requesting' || state === 'listening' || state === 'processing';
  const message =
    state === 'requesting'
      ? 'Requesting microphone permission…'
      : state === 'listening'
        ? 'Listening. Stop to transcribe your recording.'
        : state === 'processing'
          ? 'Transcribing your recording…'
          : state === 'ready'
            ? 'Transcript added to the message. Review or edit it before sending.'
            : state === 'cancelled'
              ? 'Dictation cancelled. No transcript was added.'
              : errorMessage;
  const isError = state === 'permission-error' || state === 'unavailable' || state === 'error';

  return (
    <>
      <button
        type="button"
        className="th-composer-attach"
        aria-label={state === 'listening' ? 'Stop and transcribe' : 'Start voice dictation'}
        title={
          state === 'listening' ? 'Stop and transcribe recording' : 'Record speech for dictation'
        }
        disabled={disabled || state === 'requesting' || state === 'processing'}
        onClick={state === 'listening' ? stopAndTranscribe : () => void start()}
      >
        {state === 'listening' ? '■' : '♫'}
      </button>
      {active && (
        <button
          type="button"
          className="th-composer-attach"
          aria-label="Cancel dictation"
          title="Cancel dictation and discard this recording"
          disabled={disabled}
          onClick={() => cancel()}
        >
          ×
        </button>
      )}
      {message && (
        <span
          className="th-composer-voice-status"
          role={isError ? 'alert' : 'status'}
          aria-live={isError ? 'assertive' : 'polite'}
        >
          {message}
        </span>
      )}
    </>
  );
}
