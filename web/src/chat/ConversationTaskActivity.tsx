import type { WorkspaceApi } from '../api/client';
import type { SupervisorEvent, SupervisorTask } from '../api/control';
import { Chip, Notice } from '../components/ui';
import { formatDate, muted, outline } from '../components/styles';
import { MarkdownMessage } from './MarkdownMessage';
import { ChildTaskStatus } from '../pages/ChildTaskStatus';
import { controlError, taskHref } from '../pages/controlState';
import { useTaskProgress } from '../pages/useTaskProgress';

const stateNames: Record<SupervisorTask['state'], string> = {
  CREATED: 'Queued',
  PLANNING: 'Planning',
  RUNNING: 'Running',
  VERIFYING: 'Verifying',
  WAITING_APPROVAL: 'Awaiting approval',
  PAUSED: 'Paused',
  COMPLETED: 'Completed',
  FAILED: 'Failed',
  REJECTED: 'Rejected',
  CANCELLED: 'Cancelled',
};

function eventLabel(event: SupervisorEvent) {
  if (event.event_type === 'task.created' || event.event_type === 'link_task.created')
    return 'Supervisor task created';
  if (event.event_type === 'link_task.queued') return 'Task queued for execution';
  if (event.event_type === 'agent.child_task.authorized') return 'A child agent was assigned';
  if (event.event_type === 'agent.child_task.linked') return 'Child agent linked to this task';
  if (event.event_type === 'agent.child_task.updated') {
    const childState = event.payload.state;
    if (childState === 'COMPLETED') return 'Child agent completed';
    if (childState === 'FAILED') return 'Child agent failed';
    if (childState === 'REJECTED') return 'Child agent was rejected';
    if (childState === 'CANCELLED') return 'Child agent was cancelled';
  }
  if (event.event_type === 'agent.synthesis.waiting_for_children')
    return 'Waiting for child agent results';
  if (event.event_type === 'agent.synthesis.started') return 'Synthesizing child agent results';
  if (event.event_type === 'agent.synthesis.completed')
    return 'Final response synthesized from child results';
  if (event.event_type === 'agent.synthesis.retry_scheduled')
    return 'Retrying final result synthesis';
  if (event.event_type === 'agent.synthesis.failed') return 'Final result synthesis failed';
  if (event.event_type === 'agent.synthesis.blocked')
    return 'Final result synthesis is paused for review';
  if (event.event_type === 'agent.synthesis.cancelled') return 'Result synthesis cancelled';
  if (event.event_type === 'link_task.completed') return 'Supervisor task completed';
  if (event.event_type === 'link_task.failed') return 'Supervisor task failed';
  if (event.event_type === 'approval.consumed') return 'Owner approval consumed';
  if (event.event_type === 'approval.decision') return 'Owner approval decision recorded';
  if (event.event_type === 'task.state') {
    const next = event.payload.to;
    if (typeof next === 'string' && next in stateNames)
      return `Task state: ${stateNames[next as SupervisorTask['state']]}`;
  }
  return 'Supervisor activity recorded';
}

export function ConversationTaskActivity({
  api,
  taskId,
  connected,
  onHide,
}: {
  api: WorkspaceApi;
  taskId: string;
  connected: boolean;
  onHide: () => void;
}) {
  const { task, timeline, mode, error, retry } = useTaskProgress(api, taskId, connected);
  const events = timeline.events.slice(-4);
  const progressLabel =
    !connected || mode === 'reconnecting'
      ? 'Reconnecting to saved task activity'
      : mode === 'history'
        ? 'Showing saved task activity'
        : mode === 'following'
          ? 'Receiving Supervisor updates'
          : 'Loading Supervisor activity';

  return (
    <section
      aria-label="Supervisor task activity"
      aria-busy={mode === 'loading' || mode === 'reconnecting'}
      className="mx-4 rounded-2xl border border-white/10 bg-white/[.035] p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">Task activity</h3>
          <p role="status" className={`mt-1 text-xs ${muted}`}>
            {progressLabel}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {task && <Chip>{stateNames[task.state]}</Chip>}
          <button type="button" className={outline} onClick={() => onHide()}>
            Hide
          </button>
        </div>
      </div>
      {error !== undefined && (
        <Notice error retry={connected ? retry : undefined}>
          {controlError(error, 'read task progress')}
        </Notice>
      )}
      {!task && !error && <p className={`mt-3 text-xs ${muted}`}>Waiting for saved task state.</p>}
      {task && (
        <>
          <p className={`mt-3 text-sm ${muted}`}>{task.summary || 'Supervisor task'}</p>
          {task.state === 'WAITING_APPROVAL' && (
            <Notice>
              This task needs an owner decision. Review the exact request in{' '}
              <a className="underline" href="#/approvals">
                Approvals
              </a>
              .
            </Notice>
          )}
          {events.length > 0 && (
            <ol aria-label="Recent task events" className="mt-3 space-y-1.5">
              {events.map(event => (
                <li key={event.seq} className={`text-xs ${muted}`}>
                  <span>{eventLabel(event)}</span>
                  <time className="ml-2" dateTime={event.created_at}>
                    {formatDate(event.created_at)}
                  </time>
                </li>
              ))}
            </ol>
          )}
          {task.state === 'COMPLETED' && task.result_text && (
            <details className="mt-3" open>
              <summary className="cursor-pointer text-xs font-semibold">
                Show saved task result
              </summary>
              <div className="mt-2 max-h-80 overflow-auto rounded-xl border border-white/10 p-3 text-sm leading-6">
                <MarkdownMessage content={task.result_text} />
              </div>
            </details>
          )}
          {(task.state === 'FAILED' || task.state === 'REJECTED' || task.state === 'CANCELLED') && (
            <p className={`mt-3 text-xs ${muted}`}>
              {task.state === 'FAILED'
                ? 'Task failed'
                : task.state === 'REJECTED'
                  ? 'Task was rejected'
                  : 'Task was cancelled'}
              {task.error_code ? ` (${task.error_code})` : ''}.
            </p>
          )}
          <ChildTaskStatus
            api={api}
            parentTaskId={taskId}
            connected={connected}
            eventCursor={events.at(-1)?.seq}
            openInAutonomousWorkspace
          />
          <a className={`${outline} mt-3 inline-flex`} href={taskHref(taskId)}>
            Open full task details
          </a>
        </>
      )}
    </section>
  );
}
