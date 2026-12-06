import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { WebMessage, WorkspaceApi } from '../api/client';
import { Message } from './ConversationWorkspace';

const failed: WebMessage = {
  id: 'c57fd9de-4ab4-471a-afdf-b4e05455172a',
  conversation_id: '386c312d-7b1f-4612-bc47-6fa3e5a621ac',
  role: 'assistant',
  content: '',
  status: 'failed',
  response_to: null,
  error_code: 'image_input_unsupported',
  created_at: '2026-12-05T10:00:00Z',
  updated_at: '2026-12-05T10:00:01Z',
};

describe('conversation image failures', () => {
  it.each([
    ['image_input_unsupported', 'This model cannot receive image pixels'],
    ['image_preparation_failed', 'The host could not prepare the image'],
    ['image_context_limit', 'Send fewer images in one message'],
    ['generation_failed', 'The configured model could not complete the response'],
  ])('announces the durable %s failure and offers reuse', async (code, explanation) => {
    const reuse = vi.fn();
    const synthesize = vi.fn<WorkspaceApi['synthesizeSpeech']>();
    render(
      <Message
        message={{ ...failed, error_code: code }}
        synthesize={synthesize}
        cancellation={false}
        reuse={reuse}
      />
    );
    expect(screen.getByRole('alert')).toHaveTextContent(explanation);
    expect(screen.queryByRole('button', { name: 'Listen to response' })).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Reuse prompt' }));
    expect(reuse).toHaveBeenCalledTimes(1);
    expect(synthesize).not.toHaveBeenCalled();
  });

  it('keeps a real partial response separate from the completed result', () => {
    const synthesize = vi.fn<WorkspaceApi['synthesizeSpeech']>();
    const message: WebMessage = { ...failed, status: 'running', error_code: null };
    const { rerender } = render(
      <Message
        message={message}
        synthesize={synthesize}
        cancellation={false}
        live={{
          conversationId: message.conversation_id,
          responseId: message.id,
          mode: 'engine_stream',
          partial: 'A blue circle',
        }}
      />
    );
    expect(screen.getByRole('status')).toHaveTextContent('Receiving response');
    expect(screen.getByLabelText('Partial response')).toHaveTextContent('A blue circle');
    expect(screen.queryByRole('button', { name: 'Listen to response' })).not.toBeInTheDocument();
    rerender(
      <Message
        message={{
          ...message,
          status: 'completed',
          content: 'A blue circle on a white background.',
        }}
        synthesize={synthesize}
        cancellation={false}
      />
    );
    expect(screen.queryByLabelText('Partial response')).not.toBeInTheDocument();
    expect(screen.getByText('A blue circle on a white background.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Listen to response' })).toBeVisible();
    expect(synthesize).not.toHaveBeenCalled();
  });
});
