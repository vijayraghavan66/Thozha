import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { WorkspaceApi } from '../api/client';
import type { SupervisorEvent, SupervisorTask } from '../api/control';
import { ConversationTaskActivity } from './ConversationTaskActivity';

const progress = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
vi.mock('../pages/useTaskProgress', () => ({
  useTaskProgress: () => progress.current,
}));
vi.mock('../pages/ChildTaskStatus', () => ({
  ChildTaskStatus: () => <div aria-label="Child agent activity">Child status fixture</div>,
}));

const taskId = 'e9695fc41e3a48baaf52211dd6f92a06';
const task: SupervisorTask = {
  task_id: taskId,
  conversation_id: null,
  state: 'COMPLETED',
  summary: 'Task completed with verified output.',
  result_text: 'The isolated child found the relevant file and verified the summary.',
  result_digest: 'a'.repeat(64),
  idempotent_replay: false,
  error_code: null,
};
const event: SupervisorEvent = {
  seq: 4,
  event_type: 'agent.child_task.authorized',
  created_at: '2026-12-04T04:00:00Z',
  payload: { child_task_id: 'b'.repeat(32) },
};
const synthesisEvent: SupervisorEvent = {
  seq: 6,
  event_type: 'agent.synthesis.completed',
  created_at: '2026-12-04T04:00:06Z',
  payload: { state: 'COMPLETED', result_digest: 'a'.repeat(64) },
};
const childUpdateEvent: SupervisorEvent = {
  seq: 5,
  event_type: 'agent.child_task.updated',
  created_at: '2026-12-04T04:00:05Z',
  payload: { child_task_id: 'b'.repeat(32), state: 'COMPLETED' },
};

function renderPanel(onHide = vi.fn()) {
  progress.current = {
    task,
    timeline: { total: 6, events: [event, childUpdateEvent, synthesisEvent] },
    mode: 'history',
    error: undefined,
    retry: vi.fn(),
  };
  return render(
    <ConversationTaskActivity api={{} as WorkspaceApi} taskId={taskId} connected onHide={onHide} />
  );
}

afterEach(() => {
  progress.current = {};
});

describe('conversation task activity', () => {
  it('shows persisted task state, actual event labels, child panel and saved result', async () => {
    renderPanel();
    expect(screen.getByRole('status')).toHaveTextContent('Showing saved task activity');
    expect(screen.getByText('Completed')).toBeVisible();
    expect(screen.getByText('Task completed with verified output.')).toBeVisible();
    expect(screen.getByText('A child agent was assigned')).toBeVisible();
    expect(screen.getByText('Child agent completed')).toBeVisible();
    expect(screen.getByText('Final response synthesized from child results')).toBeVisible();
    expect(screen.getByLabelText('Child agent activity')).toBeVisible();
    expect(
      screen.getByText(/The isolated child found the relevant file and verified the summary\./)
    ).toBeVisible();
    expect(screen.getByRole('link', { name: 'Open full task details' })).toHaveAttribute(
      'href',
      `#/tasks?task=${taskId}`
    );
  });

  it('hides the panel only when the owner asks', async () => {
    const user = userEvent.setup();
    const onHide = vi.fn();
    renderPanel(onHide);
    await user.click(screen.getByRole('button', { name: 'Hide' }));
    expect(onHide).toHaveBeenCalledExactlyOnceWith();
  });
});
