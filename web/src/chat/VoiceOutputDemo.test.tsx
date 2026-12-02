import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { VoiceOutputDemo } from './VoiceOutputDemo';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('simulates Piper output silently without touching audio APIs', () => {
  vi.useFakeTimers();
  const audio = vi.fn();
  const speech = vi.fn();
  vi.stubGlobal('Audio', audio);
  vi.stubGlobal('speechSynthesis', { speak: speech });
  render(<VoiceOutputDemo text="A task is complete." />);

  fireEvent.click(screen.getByRole('button', { name: 'Preview speech response silently' }));
  expect(screen.getByRole('status')).toHaveTextContent('Simulating piper output; no audio is played');
  act(() => vi.advanceTimersByTime(700));
  expect(screen.getByRole('status')).toHaveTextContent('piper preview completed silently');
  expect(audio).not.toHaveBeenCalled();
  expect(speech).not.toHaveBeenCalled();
});

it('allows backend selection and stops a silent preview', () => {
  vi.useFakeTimers();
  const audio = vi.fn();
  vi.stubGlobal('Audio', audio);
  render(<VoiceOutputDemo text="A task failed." />);

  fireEvent.change(screen.getByRole('combobox', { name: 'Silent speech backend' }), {
    target: { value: 'kokoro' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Preview speech response silently' }));
  fireEvent.click(screen.getByRole('button', { name: 'Stop silent speech preview' }));
  act(() => vi.runAllTimers());
  expect(screen.getByRole('status')).toHaveTextContent('Speech preview stopped; no audio was played');
  expect(audio).not.toHaveBeenCalled();
});
