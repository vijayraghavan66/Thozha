import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import type { WorkspaceApi } from '../api/client';
import type { SupervisorTask } from '../api/control';
import { AutonomousWorkspace } from './AutonomousWorkspace';
import { TaskDetail } from './TaskDetail';

const taskId = 'a'.repeat(32);
const conversationId = 'b'.repeat(32);
const deviceId = 'c'.repeat(32);

beforeAll(() => {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {
    configurable: true,
    value(this: HTMLDialogElement) {
      this.open = true;
    },
  });
  Object.defineProperty(HTMLDialogElement.prototype, 'close', {
    configurable: true,
    value(this: HTMLDialogElement) {
      this.open = false;
    },
  });
});

function makeTask(state: SupervisorTask['state']): SupervisorTask {
  return {
    task_id: taskId,
    conversation_id: conversationId,
    state,
    summary: 'Inspect the saved task history',
    result_text: state === 'COMPLETED' ? 'The original task result.' : null,
    result_digest: state === 'COMPLETED' ? 'd'.repeat(64) : null,
    idempotent_replay: false,
    error_code: null,
  };
}

function renderWorkspace(task: SupervisorTask) {
  const api = {
    supervisorReadiness: vi.fn().mockResolvedValue({
      status: 'ready',
      components: {
        authentication: { browser_session: 'authenticated', codex_sdk: 'verified_this_process' },
        device_mapping: { state: 'ready', active_device_count: 1 },
        engine: { state: 'ready' },
        supervisor_worker: { state: 'ready' },
        automation_scheduler: { state: 'ready' },
      },
    }),
    listTasks: vi.fn().mockResolvedValue({ tasks: [task] }),
    listDevelopmentWorkspaces: vi.fn().mockResolvedValue({
      workspaces: [{ id: 'fixture-workspace', name: 'Fixture workspace', file_count: 2 }],
    }),
    getTask: vi.fn().mockResolvedValue(task),
    getTaskEvents: vi.fn().mockImplementation(async (requestedTaskId: string, after: number) => ({
      task_id: requestedTaskId,
      events: [],
      next_seq: after,
    })),
    streamTaskEvents: vi.fn().mockImplementation(
      async (
        _requestedTaskId: string,
        _after: number,
        signal: AbortSignal,
        onOpen: () => void
      ) => {
        onOpen();
        await new Promise<void>(resolve => {
          signal.addEventListener('abort', () => resolve(), { once: true });
        });
      }
    ),
    listChildTasks: vi.fn().mockResolvedValue({ parent_task_id: taskId, children: [] }),
    cancelTask: vi.fn(),
    submitTask: vi.fn().mockResolvedValue({
      task_id: 'e'.repeat(32),
      conversation_id: conversationId,
      state: 'CREATED',
      summary: '',
      result_text: null,
      result_digest: null,
      idempotent_replay: false,
      error_code: null,
    }),
  } as unknown as WorkspaceApi;
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <AutonomousWorkspace
        api={api}
        devices={[{ device_id: deviceId, device_name: 'Fixture device' }]}
        connected
        initialTaskId={taskId}
        clearDraft={vi.fn()}
      />
    </QueryClientProvider>
  );
  return api;
}

describe('Supervisor task continuation composer', () => {
  it('starts a paused task as a new, reviewed task with a fresh objective and explicit scope/workspace', async () => {
    const user = userEvent.setup();
    const api = renderWorkspace(makeTask('PAUSED'));
    await screen.findByText(/This task was paused/);

    await user.click(screen.getByRole('button', { name: 'Continue as a new task' }));
    expect(api.submitTask).not.toHaveBeenCalled();
    const objective = screen.getByLabelText(
      'New objective (review and edit before submitting)'
    ) as HTMLTextAreaElement;
    expect(objective.value).toContain('will not be replayed');
    expect(screen.getByRole('radio', { name: 'read only' })).not.toBeChecked();
    expect(screen.getByLabelText('Target device (required for execution)')).toBeInTheDocument();

    await user.click(screen.getByRole('radio', { name: 'read only' }));
    await user.selectOptions(
      screen.getByLabelText('Target device (required for execution)'),
      deviceId
    );
    await user.click(screen.getByRole('button', { name: 'Submit task' }));
    expect(await screen.findByText('Add a fresh objective before creating the recovery task.')).toBeVisible();
    expect(api.submitTask).not.toHaveBeenCalled();

    await user.clear(objective);
    await user.type(objective, 'Review the saved events and continue by checking the current status.');
    await user.click(screen.getByRole('radio', { name: 'development' }));
    const workspace = await screen.findByLabelText(/Project workspace/);
    await user.selectOptions(workspace, 'fixture-workspace');
    await user.selectOptions(
      screen.getByLabelText('Target device (required for execution)'),
      deviceId
    );
    await user.click(screen.getByRole('button', { name: 'Submit task' }));

    await waitFor(() => expect(api.submitTask).toHaveBeenCalledOnce());
    const body = vi.mocked(api.submitTask).mock.calls[0][0];
    expect(body.objective).toBe(
      'Review the saved events and continue by checking the current status.'
    );
    expect(body.conversation_id).toBe(conversationId);
    expect(body.capability_scope).toEqual(['development']);
    expect(body.workspace_preset_id).toBe('fixture-workspace');
    expect(body.requester_device_id).toBe(deviceId);
    expect(body.idempotency_key).not.toBe('prior-task-idempotency-key');
    expect(body).not.toHaveProperty('parent_task_id');
    expect(body).not.toHaveProperty('approval_id');
    expect(body).not.toHaveProperty('expected_operation_digest');
  });

  it('prefills a completed follow-up as editable text and preserves its conversation ID', async () => {
    const user = userEvent.setup();
    const api = renderWorkspace(makeTask('COMPLETED'));
    await screen.findByRole('button', { name: 'Show result' });
    await user.click(screen.getByRole('button', { name: 'Show result' }));
    await screen.findByText('The original task result.');
    await user.click(screen.getByRole('button', { name: 'Ask a follow-up' }));
    expect(api.submitTask).not.toHaveBeenCalled();

    const objective = screen.getByLabelText('Goal') as HTMLTextAreaElement;
    expect(objective.value).toContain('The original task result.');
    expect(objective.value).toContain('Please help me continue from here.');
    fireEvent.change(objective, { target: { value: 'Use that result to provide a concise checklist.' } });
    await user.click(screen.getByRole('radio', { name: 'read only' }));
    await user.selectOptions(
      screen.getByLabelText('Target device (required for execution)'),
      deviceId
    );
    await user.click(screen.getByRole('button', { name: 'Submit task' }));

    await waitFor(() => expect(api.submitTask).toHaveBeenCalledOnce());
    const body = vi.mocked(api.submitTask).mock.calls[0][0];
    expect(body.objective).toBe('Use that result to provide a concise checklist.');
    expect(body.conversation_id).toBe(conversationId);
    expect(body.capability_scope).toEqual(['read_only']);
  });

  it('offers the same new-task recovery from the shared TaskDetail view', async () => {
    const user = userEvent.setup();
    const task = makeTask('PAUSED');
    const api = {
      getTask: vi.fn().mockResolvedValue(task),
      getTaskEvents: vi.fn().mockResolvedValue({ task_id: taskId, events: [], next_seq: 0 }),
      streamTaskEvents: vi.fn().mockImplementation(
        async (
          _requestedTaskId: string,
          _after: number,
          signal: AbortSignal,
          onOpen: () => void
        ) => {
          onOpen();
          await new Promise<void>(resolve => {
            signal.addEventListener('abort', () => resolve(), { once: true });
          });
        }
      ),
      listChildTasks: vi.fn().mockResolvedValue({ parent_task_id: taskId, children: [] }),
      cancelTask: vi.fn(),
    } as unknown as WorkspaceApi;
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const onStartNewTask = vi.fn();
    render(
      <QueryClientProvider client={queryClient}>
        <TaskDetail
          api={api}
          taskId={taskId}
          connected
          onStartNewTask={onStartNewTask}
        />
      </QueryClientProvider>
    );
    await screen.findByText(/This task was paused/);
    await user.click(screen.getByRole('button', { name: 'Continue as a new task' }));
    expect(onStartNewTask).toHaveBeenCalledWith(
      'The previous task was paused and will not be replayed. My new objective: ',
      conversationId,
      true,
      true
    );
  });
});
