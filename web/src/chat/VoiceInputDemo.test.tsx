import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { VoiceInputDemo, voiceDemoTranscript } from './VoiceInputDemo';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('announces simulated voice events and inserts a sample without accessing audio devices', () => {
  vi.useFakeTimers();
  const onTranscript = vi.fn();
  const audioDevices = vi.fn();
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: audioDevices } });
  render(<VoiceInputDemo disabled={false} onTranscript={onTranscript} />);

  fireEvent.click(screen.getByRole('button', { name: 'Start voice input demo' }));
  expect(screen.getByRole('status')).toHaveTextContent('No microphone is accessed');
  act(() => vi.advanceTimersByTime(650));
  expect(screen.getByRole('status')).toHaveTextContent('transcribing simulated speech');
  act(() => vi.advanceTimersByTime(650));
  expect(screen.getByRole('status')).toHaveTextContent('transcript added to the draft');
  expect(onTranscript).toHaveBeenCalledExactlyOnceWith(voiceDemoTranscript);
  expect(audioDevices).not.toHaveBeenCalled();
});

it('lets the user cancel the mocked capture before transcription', () => {
  vi.useFakeTimers();
  const onTranscript = vi.fn();
  render(<VoiceInputDemo disabled={false} onTranscript={onTranscript} />);
  fireEvent.click(screen.getByRole('button', { name: 'Start voice input demo' }));
  fireEvent.click(screen.getByRole('button', { name: 'Cancel voice demo' }));
  act(() => vi.runAllTimers());
  expect(onTranscript).not.toHaveBeenCalled();
});
