import { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import type { WorkspaceApi } from '../api/client';
import type { SupervisorChildTask } from '../api/control';
import { formatDate, muted, outline } from '../components/styles';
import { Chip, Loading, Notice } from '../components/ui';
import { controlError, taskHref } from './controlState';
import { childTaskPollInterval } from './childTaskStatusConfig';

const childTasksKey = (parentTaskId: string) =>
  ['web-control', 'child-tasks', parentTaskId] as const;

function boundedSummary(summary: string | null) {
  if (!summary) return null;
  return Array.from(summary, character => {
    const code = character.charCodeAt(0);
    return code < 0x20 || (code >= 0x7f && code <= 0x9f) ? ' ' : character;
  })
    .join('')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 240);
}

function ChildTaskRow({
  child,
  openInAutonomousWorkspace,
}: {
  child: SupervisorChildTask;
  openInAutonomousWorkspace: boolean;
}) {
  const summary = boundedSummary(child.result_summary);
  const openHref = openInAutonomousWorkspace
    ? `#/autonomous-workspace?task=${encodeURIComponent(child.task_id)}`
    : taskHref(child.task_id);
  return (
    <li className="rounded-xl border border-white/10 bg-white/[.025] p-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-semibold">{child.agent_identity}</p>
          <p className={`mt-1 text-sm ${muted}`}>{child.assigned_task_title}</p>
          <p className={`mt-1 break-all ${muted}`}>{child.task_id}</p>
          <dl className={`mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] ${muted}`}>
            <div>
              <dt className="inline font-medium">Created: </dt>
              <dd className="inline">{formatDate(child.created_at)}</dd>
            </div>
            <div>
              <dt className="inline font-medium">Started: </dt>
              <dd className="inline">
                {child.started_at ? formatDate(child.started_at) : 'Not reported'}
              </dd>
            </div>
            <div>
              <dt className="inline font-medium">Completed: </dt>
              <dd className="inline">
                {child.completed_at ? formatDate(child.completed_at) : 'Not reported'}
              </dd>
            </div>
          </dl>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Chip>{child.state.replace(/_/g, ' ')}</Chip>
          <a className={outline} href={openHref}>
            Open
          </a>
        </div>
      </div>
      <div className="mt-3 border-t border-white/[.07] pt-3">
        <p className="text-[11px] font-medium">Live progress</p>
        <p className={`mt-1 text-xs ${muted}`}>{child.progress_summary}</p>
        <p className={`mt-2 text-xs ${muted}`}>
          Latest activity: {child.latest_activity}
          {child.latest_activity_at ? ` · ${formatDate(child.latest_activity_at)}` : ''}
        </p>
        <p className={`mt-2 text-xs ${muted}`}>Tool activity: {child.tool_activity_summary}</p>
      </div>
      <div className="mt-3 border-t border-white/[.07] pt-3">
        <p className="text-[11px] font-medium">Bounded result summary</p>
        <p className={`mt-1 text-xs leading-5 ${muted}`}>
          {summary || 'No result summary was reported.'}
        </p>
        {child.result_digest && (
          <p className={`mt-2 break-all text-[11px] ${muted}`}>
            Result SHA-256: {child.result_digest}
          </p>
        )}
      </div>
    </li>
  );
}

export function ChildTaskStatus({
  api,
  parentTaskId,
  connected,
  eventCursor,
  openInAutonomousWorkspace = false,
}: {
  api: WorkspaceApi;
  parentTaskId: string;
  connected: boolean;
  eventCursor?: number;
  openInAutonomousWorkspace?: boolean;
}) {
  const cache = useQueryClient();
  const queryKey = childTasksKey(parentTaskId);
  const children = useQuery({
    queryKey,
    queryFn: ({ signal }) => api.listChildTasks(parentTaskId, signal),
    enabled: connected,
    refetchInterval: query => childTaskPollInterval(query.state.data?.children),
    refetchIntervalInBackground: false,
  });

  useEffect(() => {
    if (connected && eventCursor != null)
      void cache.invalidateQueries({
        queryKey: childTasksKey(parentTaskId),
        refetchType: 'active',
      });
  }, [cache, connected, eventCursor, parentTaskId]);

  return (
    <section aria-label="Child tasks" className="mt-4 space-y-3">
      <h4 className="text-sm font-semibold">Child tasks</h4>
      {children.isPending && connected && <Loading label="Loading child task status…" />}
      {children.isError && (
        <Notice error retry={connected ? () => void children.refetch() : undefined}>
          {controlError(children.error, 'read child task status')}
        </Notice>
      )}
      {children.isSuccess && children.data.children.length === 0 && (
        <p className={muted}>No child tasks were reported.</p>
      )}
      {children.isSuccess && children.data.children.length > 0 && (
        <>
          {children.data.aggregate_summary && (
            <div
              className="rounded-xl border border-white/10 bg-white/[.025] p-3"
            >
              <h5 className="text-xs font-semibold">Aggregated child results</h5>
              <p className={`mt-1 text-xs ${muted}`}>{children.data.aggregate_summary}</p>
            </div>
          )}
          <ul className="space-y-2">
            {children.data.children.map(child => (
              <ChildTaskRow
                key={child.task_id}
                child={child}
                openInAutonomousWorkspace={openInAutonomousWorkspace}
              />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
