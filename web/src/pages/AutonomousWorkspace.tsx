import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Chip,
  Head,
  Line,
  Modal,
  Notice,
  Panel,
  Row,
  Loading,
  Unavailable,
} from '../components/ui';
import { field, formatDate, muted, outline, solid } from '../components/styles';
import { type WorkspaceApi } from '../api/client';
import {
  type SupervisorArtifact,
  type SupervisorEvent,
  type SupervisorTask,
  type TaskInput,
  type TaskScope,
} from '../api/control';
import { approvalsKey, controlError, tasksKey } from './controlState';
import { isTerminalTask, useTaskProgress } from './useTaskProgress';
import { taskListState, type TaskFilter } from './taskFilterState';
import { MarkdownMessage } from '../chat/MarkdownMessage';
import { CancellationStatus } from './CancellationStatus';
import { ChildTaskStatus } from './ChildTaskStatus';

function newConversationId() {
  return crypto.randomUUID().replace(/-/g, '').toLowerCase();
}

function AgentStatus({ api, connected }: { api: WorkspaceApi; connected: boolean }) {
  const readiness = useQuery({
    queryKey: ['web-control', 'supervisor-readiness'],
    queryFn: ({ signal }) => api.supervisorReadiness(signal),
    enabled: connected,
    refetchInterval: connected ? 30_000 : false,
  });
  const worker = readiness.data?.components.supervisor_worker;
  const engine = readiness.data?.components.engine;
  const label = !connected
    ? 'Connection unverified'
    : readiness.isPending
      ? 'Checking status…'
      : readiness.isError
        ? 'Status unavailable'
        : worker?.state === 'ready' && engine?.state === 'ready'
          ? 'Ready'
          : 'Needs attention';
  return (
    <Panel cls="p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-xs font-semibold">Agent status</h2>
          <p role="status" className={`mt-1 ${muted}`}>
            {label}
          </p>
        </div>
        <Chip>{readiness.data?.status?.toUpperCase() ?? 'WEB v1'}</Chip>
      </div>
      {readiness.data && (
        <p className={`mt-2 text-[11px] ${muted}`}>
          Supervisor worker: {worker?.state ?? 'unknown'} · Engine: {engine?.state ?? 'unknown'} ·
          Device mapping: {readiness.data.components.device_mapping.state}
        </p>
      )}
      <p className={`mt-2 text-[11px] ${muted}`}>
        Web v1 reports service readiness; installed-agent inventory is not exposed.
      </p>
      {readiness.isError && (
        <button
          type="button"
          className={`${outline} mt-2`}
          onClick={() => void readiness.refetch()}
        >
          Retry status
        </button>
      )}
    </Panel>
  );
}

function TaskArtifacts({
  api,
  taskId,
  connected,
}: {
  api: WorkspaceApi;
  taskId: string;
  connected: boolean;
}) {
  const list = useQuery({
    queryKey: ['web-control', 'artifacts', taskId],
    queryFn: ({ signal }) => api.listArtifacts(taskId, signal),
    enabled: connected,
  });
  const download = useRef<AbortController | null>(null);
  const [working, setWorking] = useState<string>();
  const [message, setMessage] = useState<{ error: boolean; text: string }>();
  useEffect(() => () => download.current?.abort(), []);

  async function save(item: SupervisorArtifact) {
    if (download.current) return;
    const controller = new AbortController();
    download.current = controller;
    setWorking(item.artifact_id);
    setMessage(undefined);
    try {
      const zip = await api.downloadArtifact(item, controller.signal);
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(zip);
      const link = document.createElement('a');
      link.href = url;
      link.download = item.file_name.toLowerCase().endsWith('.zip')
        ? item.file_name
        : `${item.artifact_id}.zip`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 30_000);
      setMessage({
        error: false,
        text: 'Archive verified against the server SHA-256 and sent to your downloads.',
      });
    } catch (error) {
      if (!controller.signal.aborted)
        setMessage({
          error: true,
          text: `${controlError(error, 'download the archive')} No file was saved.`,
        });
    } finally {
      if (download.current === controller) {
        download.current = null;
        if (!controller.signal.aborted) setWorking(undefined);
      }
    }
  }

  return (
    <section className="mt-3" aria-label="Task artifacts">
      {!connected && <p className={muted}>Reconnect to check saved task artifacts.</p>}
      {list.isPending && connected && <Loading label="Checking for authorized artifacts…" />}
      {list.isError && (
        <Notice error retry={connected ? () => void list.refetch() : undefined}>
          {controlError(list.error, 'list artifacts')}
        </Notice>
      )}
      {list.isSuccess && list.data.artifacts.length === 0 && (
        <p className={muted}>No archives were published for this task.</p>
      )}
      {list.data?.artifacts.map(item => (
        <Row
          key={item.artifact_id}
          main={item.file_name}
          sub={`${item.size_bytes.toLocaleString()} bytes · ${item.files.length} files`}
          right={
            <button
              type="button"
              className={outline}
              disabled={!connected || Boolean(working)}
              onClick={() => void save(item)}
            >
              {working === item.artifact_id ? 'Verifying…' : 'Download ZIP'}
            </button>
          }
        />
      ))}
      {message && <Notice error={message.error}>{message.text}</Notice>}
    </section>
  );
}

function TaskList({
  api,
  connected,
  onSelect,
  filter,
  setFilter,
}: {
  api: WorkspaceApi;
  connected: boolean;
  onSelect: (taskId: string) => void;
  filter: TaskFilter;
  setFilter: (f: TaskFilter) => void;
}) {
  const list = useQuery({
    queryKey: [...tasksKey, filter],
    queryFn: ({ signal }) => api.listTasks(taskListState(filter), 100, signal),
    enabled: connected,
  });

  const filtered = (list.data?.tasks ?? []).filter(task => {
    if (filter === 'waiting-approval') return task.state === 'WAITING_APPROVAL';
    if (filter === 'failed') return task.state === 'FAILED';
    if (filter === 'rejected') return task.state === 'REJECTED';
    if (filter === 'completed') return task.state === 'COMPLETED';
    return true;
  });

  return (
    <section aria-label="Supervisor task history">
      <Panel cls="p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-semibold">Supervisor tasks</h2>
          <div className="flex flex-wrap gap-2">
            {(
              [
                'all',
                'active',
                'waiting-approval',
                'failed',
                'rejected',
                'completed',
              ] as TaskFilter[]
            ).map(f => (
              <button
                key={f}
                type="button"
                className={f === filter ? solid : outline}
                onClick={() => setFilter(f)}
              >
                {f.replace(/-/g, ' ').replace(/\b\w/g, c => c.toUpperCase())}
              </button>
            ))}
            <button
              type="button"
              className={outline}
              disabled={!connected || list.isFetching}
              onClick={() => void list.refetch()}
            >
              Refresh
            </button>
          </div>
        </div>
        {list.isPending && connected && <Loading label="Loading supervisor tasks…" />}
        {list.isError && <Notice error>{controlError(list.error, 'list supervisor tasks')}</Notice>}
        {list.isSuccess && filtered.length === 0 && (
          <p className={`py-10 text-center ${muted}`}>
            {filter === 'all'
              ? 'No supervisor tasks were returned for this owner.'
              : `No ${filter.replace(/-/g, ' ')} tasks found.`}
          </p>
        )}
        {filtered.map(task => {
          const label = task.state.replace(/_/g, ' ');
          return (
            <Row
              key={task.task_id}
              main={task.summary || `Task ${task.task_id.slice(0, 8)}`}
              sub={`${label} · ${task.task_id.slice(0, 8)}`}
              right={
                <div className="flex flex-wrap gap-2">
                  <Chip>{label}</Chip>
                  <button
                    type="button"
                    className={outline}
                    onClick={() => onSelect(task.task_id)}
                    aria-label={`Open details for ${task.summary || task.task_id}`}
                  >
                    Open
                  </button>
                </div>
              }
            />
          );
        })}
      </Panel>
    </section>
  );
}

function NewTaskForm({
  api,
  devices,
  connected,
  initialObjective,
  initialConversationId,
  requireFreshObjective = false,
  requireOwnerChoices = false,
  clearDraft,
  onSuccess,
  onClose,
}: {
  api: WorkspaceApi;
  devices: { device_id: string; device_name: string }[];
  connected: boolean;
  initialObjective?: string;
  initialConversationId?: string;
  requireFreshObjective?: boolean;
  requireOwnerChoices?: boolean;
  clearDraft: () => void;
  onSuccess: (taskId: string) => void;
  onClose: () => void;
}) {
  const cache = useQueryClient();
  const [error, setError] = useState<string>();
  const [scope, setScope] = useState<TaskScope | ''>(requireOwnerChoices ? '' : 'read_only');
  const [workspacePresetId, setWorkspacePresetId] = useState('');
  const [conversationId] = useState(() => initialConversationId ?? newConversationId());
  const workspaces = useQuery({
    queryKey: ['web-control', 'development-workspaces'],
    queryFn: ({ signal }) => api.listDevelopmentWorkspaces(signal),
    enabled: connected && scope === 'development',
    retry: false,
  });
  const submit = useMutation({
    mutationFn: (input: TaskInput) => api.submitTask(input),
    onSuccess: data => {
      clearDraft();
      onSuccess(data.task_id);
      void cache.invalidateQueries({ queryKey: tasksKey });
      void cache.invalidateQueries({ queryKey: approvalsKey });
    },
    onError: err => {
      setError(controlError(err, 'submit the task'));
    },
  });

  function handleForm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!connected) return;
    const data = new FormData(event.currentTarget);
    const objective = String(data.get('objective')).trim();
    const deviceId = String(data.get('device_id'));
    if (!objective) {
      const input = event.currentTarget.elements.namedItem('objective');
      if (input instanceof HTMLInputElement) {
        input.setCustomValidity('Enter a goal.');
        input.reportValidity();
      }
      return;
    }
    if (requireFreshObjective && objective === initialObjective?.trim()) {
      setError('Add a fresh objective before creating the recovery task.');
      return;
    }
    const selectedScopeValue = String(data.get('capability') || scope);
    if (!['read_only', 'mac_read', 'assistant', 'development'].includes(selectedScopeValue)) {
      setError('Choose the capability scope for this new task.');
      return;
    }
    const selectedScope = selectedScopeValue as TaskScope;
    const capabilityScope: TaskInput['capability_scope'] = [selectedScope];
    const workspace = String(data.get('workspace_preset_id') || '');
    if (selectedScope === 'development' && !workspace) {
      setError('Choose an owner-configured disposable workspace.');
      return;
    }
    submit.mutate({
      objective,
      capability_scope: capabilityScope,
      idempotency_key: crypto.randomUUID(),
      requester_device_id: deviceId,
      conversation_id: conversationId,
      ...(selectedScope === 'development' ? { workspace_preset_id: workspace } : {}),
    });
  }

  return (
    <Modal
      title="Submit a supervisor task"
      close={onClose}
      locked={submit.isPending}
      cls="max-w-[620px]"
    >
      <form onSubmit={handleForm} className="space-y-4">
        <label className="block text-xs">
          {requireFreshObjective ? 'New objective (review and edit before submitting)' : 'Goal'}
          <textarea
            name="objective"
            className={`${field} mt-2`}
            rows={5}
            maxLength={2000}
            placeholder="Build me a portfolio website, test it, fix any issues and give me a working preview."
            defaultValue={initialObjective}
            required
          />
        </label>
        <label className="block text-xs">
          Target device (required for execution)
          <select name="device_id" className={field + ' mt-2'} required>
            <option value="" disabled>
              Choose a paired device
            </option>
            {devices.map(d => (
              <option key={d.device_id} value={d.device_id}>
                {d.device_name} · {d.device_id.slice(0, 8)}
              </option>
            ))}
          </select>
        </label>
        <fieldset className="text-xs">
          <legend className="font-semibold">Authorized capability scope</legend>
          <div className="mt-2 space-y-1">
            {['read_only', 'mac_read', 'assistant', 'development'].map(cap => (
              <label key={cap} className="flex items-center gap-2">
                <input
                  type="radio"
                  name="capability"
                  value={cap}
                  checked={scope === cap}
                  required={requireOwnerChoices}
                  onChange={() => setScope(cap as TaskScope)}
                />
                <span className={muted}>{cap.replace(/_/g, ' ')}</span>
              </label>
            ))}
          </div>
        </fieldset>
        {scope === 'development' && (
          <label className="block text-xs">
            Project workspace
            <select
              name="workspace_preset_id"
              className={`${field} mt-2`}
              value={workspacePresetId}
              onChange={event => setWorkspacePresetId(event.target.value)}
              required
            >
              <option value="">Choose an owner-configured workspace</option>
              {(workspaces.data?.workspaces ?? []).map(workspace => (
                <option key={workspace.id} value={workspace.id}>
                  {workspace.name} · {workspace.file_count} selected files
                </option>
              ))}
            </select>
            {workspaces.isPending && <span role="status">Loading configured workspaces…</span>}
            {workspaces.isError && (
              <span role="alert">{controlError(workspaces.error, 'load workspaces')}</span>
            )}
            <span className={`mt-1 block ${muted}`}>
              Verified edits may be imported within these selected files; expanding scope requires
              owner approval.
            </span>
          </label>
        )}
        {error && <Notice error>{error}</Notice>}
        <div className="flex flex-wrap gap-2 pt-2">
          <button type="button" className={outline} onClick={onClose} disabled={submit.isPending}>
            Cancel
          </button>
          <button type="submit" className={solid} disabled={!connected || submit.isPending}>
            {submit.isPending ? 'Submitting…' : 'Submit task'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function TaskTimeline({
  task,
  events,
  mode,
}: {
  task?: SupervisorTask;
  events: SupervisorEvent[];
  mode: string;
}) {
  const evidence = events.filter(item =>
    /tool|approval|operation|artifact|result|error/i.test(item.event_type)
  );

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h4 className="text-xs font-semibold">Live execution timeline</h4>
        <Chip>{mode}</Chip>
      </div>
      {task && (
        <div className="rounded-lg border border-white/10 bg-white/[.03] p-3 text-xs">
          <div className="flex flex-wrap justify-between gap-2">
            <div>
              <b>Current state</b>
              <p className={muted}>{task.state.replace(/_/g, ' ')}</p>
            </div>
            <div>
              <b>Summary</b>
              <p className={muted}>{task.summary || 'No summary provided.'}</p>
            </div>
          </div>
        </div>
      )}
      {evidence.length > 0 && (
        <div>
          <h5 className="text-xs font-semibold">Tool and authorization evidence</h5>
          <ul className="mt-2 space-y-2">
            {evidence.slice(-15).map(item => (
              <li
                key={item.seq}
                className="rounded-lg border border-white/10 bg-white/[.03] p-3 text-xs"
              >
                <b>{item.event_type}</b>
                <p className={`mt-1 ${muted}`}>
                  {[
                    item.payload.to,
                    item.payload.step,
                    item.payload.operation,
                    item.payload.target,
                    item.payload.reason,
                    item.payload.error_code,
                  ]
                    .filter((value): value is string => typeof value === 'string' && Boolean(value))
                    .join(' · ')}
                </p>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div>
        <h5 className="text-xs font-semibold">All events</h5>
        {events.length === 0 && <p className={`mt-2 ${muted}`}>No events loaded yet.</p>}
        {events.length > 0 && (
          <ol className="mt-2 max-h-[420px] overflow-auto rounded-xl border border-white/10 px-3">
            {events.map(item => (
              <li key={item.seq} className="border-b border-white/5 py-2 last:border-b-0">
                <div className="flex flex-wrap items-start justify-between gap-2 text-xs">
                  <b>{item.event_type}</b>
                  <span className={muted}>{formatDate(item.created_at)}</span>
                </div>
                <p className={`mt-1 ${muted}`}>
                  {[
                    item.payload.to,
                    item.payload.step,
                    item.payload.operation,
                    item.payload.target,
                    item.payload.reason,
                  ]
                    .filter((value): value is string => typeof value === 'string' && Boolean(value))
                    .join(' · ')}
                </p>
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  );
}

function TaskDetailPanel({
  api,
  taskId,
  connected,
  onClose,
  onFollowUp,
}: {
  api: WorkspaceApi;
  taskId: string;
  connected: boolean;
  onClose: () => void;
  onFollowUp: (
    prompt: string,
    conversationId: string | null | undefined,
    requireFreshObjective?: boolean,
    requireOwnerChoices?: boolean
  ) => void;
}) {
  const { task, timeline, mode, error, retry } = useTaskProgress(api, taskId, connected);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [showResult, setShowResult] = useState(false);
  const [showArtifacts, setShowArtifacts] = useState(false);
  const [cancelResult, setCancelResult] = useState<{
    taskId: string;
    result: Awaited<ReturnType<WorkspaceApi['cancelTask']>>;
  }>();
  const cache = useQueryClient();

  const cancel = useMutation({
    mutationFn: () => api.cancelTask(taskId),
    onSuccess: result => {
      setCancelResult({ taskId, result });
      setConfirmCancel(false);
      void cache.invalidateQueries({ queryKey: tasksKey });
      void cache.invalidateQueries({ queryKey: approvalsKey });
      retry();
    },
  });

  const terminal = task && isTerminalTask(task.state);
  const progress = !connected
    ? 'Offline · showing the last received task data.'
    : mode === 'following'
      ? 'Following supervisor events.'
      : mode === 'loading'
        ? 'Loading saved task progress…'
        : mode === 'reconnecting'
          ? 'Reconnecting and replaying saved progress.'
          : mode === 'history'
            ? 'Showing recorded task history.'
            : null;

  return (
    <Panel cls="p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">Task detail</h2>
        <div className="flex flex-wrap gap-2">
          <Chip>{taskId.slice(0, 12)}…</Chip>
          <button type="button" className={outline} onClick={onClose}>
            Close
          </button>
        </div>
      </div>
      {error !== undefined && (
        <Notice error retry={connected ? retry : undefined}>
          {(() => {
            const err: Error = error instanceof Error ? error : new Error(String(error));
            return controlError(err, 'read task progress');
          })()}
        </Notice>
      )}
      {progress && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <p role="status" className={muted}>
            {progress}
          </p>
          {connected && mode !== 'following' && (
            <button type="button" className={outline} onClick={retry}>
              Reconnect
            </button>
          )}
        </div>
      )}
      {task?.state === 'WAITING_APPROVAL' && (
        <Notice>
          This task is awaiting approval. Review the pending request in{' '}
          <a className="underline" href="#/approvals">
            Approvals
          </a>
          .
        </Notice>
      )}
      {task?.state === 'FAILED' && (
        <Notice error>
          Supervisor task failed{task.error_code ? `: ${task.error_code}` : '.'}
        </Notice>
      )}
      {task?.state === 'PAUSED' && (
        <div className="space-y-2">
          <p className={muted}>
            This task was paused. Its original action will not be replayed. Review the saved events
            and write a fresh objective to continue as a new task.
          </p>
          <button
            type="button"
            className={outline}
            disabled={!connected}
            onClick={() =>
              onFollowUp(
                'The previous task was paused and will not be replayed. My new objective: ',
                task.conversation_id,
                true,
                true
              )
            }
          >
            Continue as a new task
          </button>
        </div>
      )}
      {task?.state === 'COMPLETED' && task.result_text != null && (
        <>
          <button
            type="button"
            className={outline}
            onClick={() => setShowResult(open => !open)}
            aria-expanded={showResult}
          >
            {showResult ? 'Hide result' : 'Show result'}
          </button>
          {showResult && (
            <div className="mt-3 max-h-[420px] overflow-auto rounded-xl border border-white/10 p-3">
              <MarkdownMessage content={task.result_text} />
            </div>
          )}
          <button
            type="button"
            className={`${outline} mt-3`}
            onClick={() => {
              const context = task.result_text!.slice(0, 10_000);
              const omitted =
                task.result_text!.length > context.length ? '\n\n[Result excerpt shortened]' : '';
              onFollowUp(
                `I want to follow up on this completed task: ${task.summary || taskId}\n\nResult:\n${context}${omitted}\n\nPlease help me continue from here.`,
                task.conversation_id,
                false,
                true
              );
            }}
          >
            Ask a follow-up
          </button>
        </>
      )}
      {task?.state === 'COMPLETED' && task.result_text == null && (
        <Notice>No result text was returned by the supervisor.</Notice>
      )}
      {task && (
        <ChildTaskStatus
          api={api}
          parentTaskId={taskId}
          connected={connected}
          eventCursor={timeline.events.at(-1)?.seq}
          openInAutonomousWorkspace
        />
      )}
      {task?.state === 'COMPLETED' && (
        <div className="mt-3">
          <button
            type="button"
            className={outline}
            aria-expanded={showArtifacts}
            onClick={() => setShowArtifacts(open => !open)}
          >
            {showArtifacts ? 'Hide task artifacts' : 'Check task artifacts'}
          </button>
          {showArtifacts && <TaskArtifacts api={api} taskId={taskId} connected={connected} />}
        </div>
      )}
      {!terminal && (
        <button
          type="button"
          className={`${outline} mt-3`}
          disabled={!connected || cancel.isPending}
          onClick={() => setConfirmCancel(true)}
        >
          Cancel task
        </button>
      )}
      <div className="mt-5">
        {cancelResult?.taskId === taskId && <CancellationStatus result={cancelResult.result} />}
        <TaskTimeline task={task} events={timeline.events} mode={mode} />
      </div>
      {confirmCancel && (
        <Modal
          title="Cancel supervisor task?"
          close={() => setConfirmCancel(false)}
          locked={cancel.isPending}
        >
          <p className={muted}>
            This stops the remaining task. An operation already dispatched may not be reversible.
          </p>
          {cancel.isError && (
            <Notice error>
              {controlError(
                cancel.error instanceof Error ? cancel.error : new Error(String(cancel.error)),
                'cancel the task'
              )}
            </Notice>
          )}
          <div className="mt-4 flex flex-wrap gap-2">
            <button
              type="button"
              data-dialog-focus
              className={outline}
              disabled={cancel.isPending}
              onClick={() => setConfirmCancel(false)}
            >
              Keep task
            </button>
            <button
              type="button"
              className={solid}
              disabled={!connected || cancel.isPending || terminal}
              onClick={() => cancel.mutate()}
            >
              {cancel.isPending ? 'Cancelling…' : 'Confirm cancellation'}
            </button>
          </div>
        </Modal>
      )}
    </Panel>
  );
}

export function AutonomousWorkspace({
  api,
  devices,
  connected,
  initialTaskId,
  draft,
  clearDraft,
}: {
  api: WorkspaceApi;
  devices: { device_id: string; device_name: string }[];
  connected: boolean;
  initialTaskId?: string;
  draft?: string;
  clearDraft: () => void;
}) {
  const [selectedTask, setSelectedTask] = useState<string | undefined>(initialTaskId);
  const [showNewTask, setShowNewTask] = useState(Boolean(draft));
  const [followUpDraft, setFollowUpDraft] = useState<string>();
  const [followUpConversationId, setFollowUpConversationId] = useState<string>();
  const [requireFreshObjective, setRequireFreshObjective] = useState(false);
  const [requireOwnerChoices, setRequireOwnerChoices] = useState(false);
  const [filter, setFilter] = useState<TaskFilter>('all');

  useEffect(() => {
    if (initialTaskId) setSelectedTask(initialTaskId);
  }, [initialTaskId]);

  useEffect(() => {
    if (draft) setShowNewTask(true);
  }, [draft]);

  function clearTaskDraft() {
    clearDraft();
    setFollowUpDraft(undefined);
    setFollowUpConversationId(undefined);
    setRequireFreshObjective(false);
    setRequireOwnerChoices(false);
  }

  function startFollowUp(
    objective: string,
    conversationId: string | null | undefined,
    freshObjective = false,
    ownerChoices = false
  ) {
    setFollowUpDraft(objective);
    setFollowUpConversationId(conversationId ?? newConversationId());
    setRequireFreshObjective(freshObjective);
    setRequireOwnerChoices(ownerChoices);
    setShowNewTask(true);
  }

  function onTaskCreated(taskId: string) {
    setSelectedTask(taskId);
    setShowNewTask(false);
  }

  return (
    <>
      <Head
        label="AUTONOMOUS WORKSPACE"
        title="Assign a goal. Watch it execute."
        desc="Submit natural-language tasks, follow the live timeline, and review verified results."
        action={
          <button
            type="button"
            className={solid}
            onClick={() => setShowNewTask(true)}
            disabled={!connected}
          >
            ＋ New task
          </button>
        }
      />
      <div className="grid min-w-0 gap-4 lg:grid-cols-[320px_1fr]">
        <div className="space-y-4">
          <AgentStatus api={api} connected={connected} />
          <TaskList
            api={api}
            connected={connected}
            onSelect={setSelectedTask}
            filter={filter}
            setFilter={setFilter}
          />
          {!connected && (
            <Unavailable
              title="Backend connection unverified"
              reason="Task submission and monitoring require a healthy supervisor worker on your Mac host."
            />
          )}
        </div>
        <div className="min-w-0">
          {selectedTask ? (
            <TaskDetailPanel
              api={api}
              taskId={selectedTask}
              connected={connected}
              onClose={() => setSelectedTask(undefined)}
              onFollowUp={startFollowUp}
            />
          ) : (
            <Panel cls="p-5">
              <h2 className="font-semibold">Task overview</h2>
              <p className={`mt-2 ${muted}`}>
                Select a task from the list to follow its live execution timeline, or submit a new
                goal.
              </p>
              <div className="mt-4 space-y-2 text-xs">
                <Line
                  title="Natural-language goals"
                  desc="Describe what you want. The backend generates a plan and executes it."
                />
                <Line
                  title="Live timeline"
                  desc="Events stream from the supervisor worker with replay on reconnect."
                />
                <Line
                  title="Approvals"
                  desc="Sensitive operations require explicit owner approval with expiry."
                />
                <Line
                  title="Verified artifacts"
                  desc="Completed development tasks can publish ZIP archives with SHA-256 integrity."
                />
              </div>
            </Panel>
          )}
        </div>
      </div>
      {showNewTask && (
        <NewTaskForm
          api={api}
          devices={devices}
          connected={connected}
          initialObjective={followUpDraft ?? draft}
          initialConversationId={followUpConversationId}
          requireFreshObjective={requireFreshObjective}
          requireOwnerChoices={requireOwnerChoices}
          clearDraft={clearTaskDraft}
          onSuccess={onTaskCreated}
          onClose={() => {
            setShowNewTask(false);
            setFollowUpDraft(undefined);
            setFollowUpConversationId(undefined);
            setRequireFreshObjective(false);
            setRequireOwnerChoices(false);
          }}
        />
      )}
    </>
  );
}
