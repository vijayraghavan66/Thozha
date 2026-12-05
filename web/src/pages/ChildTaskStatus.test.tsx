import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { WorkspaceApi } from '../api/client';
import type { SupervisorChildTask } from '../api/control';
import { ChildTaskStatus } from './ChildTaskStatus';
import { childTaskPollInterval, childTaskPollIntervalMs } from './childTaskStatusConfig';

const parentTaskId = 'a'.repeat(32);
const childTaskId = 'b'.repeat(32);
const child = (state: SupervisorChildTask['state']): SupervisorChildTask => ({
  task_id: childTaskId,
  parent_task_id: parentTaskId,
  agent_identity: 'Codex Analysis · task context',
  assigned_task_title: 'Read the fixture summary',
  state,
  progress_summary: state === 'COMPLETED' ? 'Child result is ready.' : 'Executing an independent read-only task.',
  latest_activity: state === 'COMPLETED' ? 'Child result completed.' : 'Child execution started.',
  latest_activity_at: '2026-12-03T04:00:05Z',
  tool_activity_summary: 'No external tools were used; this child is read-only.',
  created_at: '2026-12-03T04:00:00Z',
  started_at: '2026-12-03T04:00:01Z',
  completed_at: state === 'COMPLETED' ? '2026-12-03T04:00:05Z' : null,
  result_digest: state === 'COMPLETED' ? 'c'.repeat(64) : null,
  result_summary: state === 'COMPLETED' ? '  Finished\u0000\nwith a safe summary.  ' : null,
});

function renderPanel(listChildTasks: WorkspaceApi['listChildTasks'], eventCursor?: number) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const api = { listChildTasks } as unknown as WorkspaceApi;
  const view = render(
    <QueryClientProvider client={queryClient}>
      <ChildTaskStatus api={api} parentTaskId={parentTaskId} connected eventCursor={eventCursor} />
    </QueryClientProvider>
  );
  return { queryClient, view };
}

afterEach(() => vi.useRealTimers());

describe('child task status panel', () => {
  it('shows the empty state when the parent has no child tasks', async () => {
    const listChildTasks = vi
      .fn()
      .mockResolvedValue({ parent_task_id: parentTaskId, children: [] });
    renderPanel(listChildTasks);

    expect(await screen.findByText('No child tasks were reported.')).toBeVisible();
    expect(listChildTasks).toHaveBeenCalledExactlyOnceWith(parentTaskId, expect.any(AbortSignal));
  });

  it('shows real child metadata, bounded summary and digest without prompt or raw result fields', async () => {
    const privateFields = {
      prompt: 'SECRET_CHILD_PROMPT',
      result_text: 'SECRET_RAW_CHILD_RESULT',
    };
    const listChildTasks = vi.fn().mockResolvedValue({
      parent_task_id: parentTaskId,
      aggregate_summary: 'Delegated results: 1 completed, 0 failed, 0 cancelled, 0 rejected.',
      children: [{ ...child('COMPLETED'), ...privateFields }],
    });
    renderPanel(listChildTasks);

    expect(await screen.findByText(childTaskId)).toBeVisible();
    expect(screen.getByText('Codex Analysis · task context')).toBeVisible();
    expect(screen.getByText('Read the fixture summary')).toBeVisible();
    expect(screen.getByText('COMPLETED')).toBeVisible();
    expect(screen.getByText('Child result is ready.')).toBeVisible();
    expect(screen.getByText(/Latest activity: Child result completed\./)).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Aggregated child results' })).toBeVisible();
    expect(
      screen.getByText('Delegated results: 1 completed, 0 failed, 0 cancelled, 0 rejected.')
    ).toBeVisible();
    expect(screen.getByText('Finished with a safe summary.')).toBeVisible();
    expect(screen.getByText(`Result SHA-256: ${'c'.repeat(64)}`)).toBeVisible();
    expect(screen.queryByText(privateFields.prompt)).not.toBeInTheDocument();
    expect(screen.queryByText(privateFields.result_text)).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open' })).toHaveAttribute(
      'href',
      `#/tasks?task=${childTaskId}`
    );
    expect(screen.getByText('Created:')).toBeInTheDocument();
    expect(screen.getByText('Started:')).toBeInTheDocument();
    expect(screen.getByText('Completed:')).toBeInTheDocument();
  });

  it('refreshes on parent events and stops polling after the child becomes terminal', async () => {
    const listChildTasks = vi
      .fn()
      .mockResolvedValueOnce({ parent_task_id: parentTaskId, children: [child('RUNNING')] })
      .mockResolvedValue({ parent_task_id: parentTaskId, children: [child('COMPLETED')] });
    const { queryClient, view } = renderPanel(listChildTasks, 1);
    expect(childTaskPollInterval([child('RUNNING')])).toBe(childTaskPollIntervalMs);
    expect(childTaskPollInterval([child('COMPLETED')])).toBe(false);
    expect(childTaskPollInterval([])).toBe(false);

    await screen.findByText('RUNNING');
    expect(screen.getByText('RUNNING')).toBeVisible();
    expect(listChildTasks).toHaveBeenCalledTimes(1);

    const api = { listChildTasks } as unknown as WorkspaceApi;
    view.rerender(
      <QueryClientProvider client={queryClient}>
        <ChildTaskStatus api={api} parentTaskId={parentTaskId} connected eventCursor={2} />
      </QueryClientProvider>
    );
    expect(await screen.findByText('COMPLETED')).toBeVisible();
    expect(listChildTasks).toHaveBeenCalledTimes(2);

    const terminal = queryClient.getQueryData(['web-control', 'child-tasks', parentTaskId]) as {
      children: SupervisorChildTask[];
    };
    expect(childTaskPollInterval(terminal.children)).toBe(false);
  });
});
