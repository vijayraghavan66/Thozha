import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { WorkspaceApi } from '../api/client';
import type { RevenueCustomer, RevenueJob, RevenueRetentionPolicy } from '../api/revenue';
import { revenueResearchRepository, revenueRetentionPolicySchema } from '../api/revenue';
import { formatDate, muted, outline } from '../components/styles';
import { Loading, Notice } from '../components/ui';
import { controlError, taskHref } from '../pages/controlState';
import { Check, Detail, Field, FormActions, TextField, TextList } from './RevenueFields';
import { humanState, lines } from './format';
import { revenueJobIsTerminal, type RevenueJobSupport } from './useRevenueJobSupport';
import { useRevenueWrite } from './useRevenueWrite';

type Scope = { api: WorkspaceApi; device: string; connected: boolean };

export function RetentionPolicyReview({ value }: { value: unknown }) {
  const result = revenueRetentionPolicySchema.safeParse(value);
  if (!result.success)
    return (
      <Notice error>
        No valid frozen source-retention policy is present. A new policy-backed proposal review is
        required before execution.
      </Notice>
    );
  const policy = result.data;
  return (
    <section className="space-y-3" aria-label="Exact source retention policy">
      <h3 className="text-sm font-semibold">Exact source-retention policy</h3>
      <dl className="grid gap-3 sm:grid-cols-2">
        <Detail label="Generated source copies">
          {policy.source_retention_days} days from the first registered execution copy
        </Detail>
        <Detail label="Task artifact retention">
          {policy.artifact_retention_days} days; source cleanup can remove registered task archives
          earlier
        </Detail>
        <Detail label="Policy revision">
          {policy.revision} · {policy.record_mode.toUpperCase()}
        </Detail>
        <Detail label="Customer reference">{policy.customer_id}</Detail>
      </dl>
      <p className={`break-all ${muted}`}>Policy SHA-256: {policy.policy_digest}</p>
      <p className={muted}>
        This exact policy is part of the review. Cleanup covers registered generated copies and task
        archives. Commercial review text, bounded task results and audit text, source hashes and
        filenames remain; those retained text records may contain source excerpts. Customer
        originals and shared Codex data remain. Proposal attachments have their own expiry. Provider
        retention is outside local cleanup. Logical removal is not secure erasure, provider/backup
        deletion or a zero-retention guarantee.
      </p>
    </section>
  );
}

export function CustomerRetentionControl(
  props: Scope & { customer: RevenueCustomer; done: () => void }
) {
  return (
    <CustomerRetention
      key={`${props.device}:${props.customer.id}:${props.customer.record_mode}`}
      {...props}
    />
  );
}

function CustomerRetention({
  api,
  device,
  connected,
  customer,
  done,
}: Scope & { customer: RevenueCustomer; done: () => void }) {
  const detail = useQuery({
    queryKey: ['revenue', device, 'customer-retention', customer.id, customer.record_mode],
    queryFn: ({ signal }) =>
      api.revenueCustomerRetention(customer.id, device, customer.record_mode, signal),
    enabled: connected,
    retry: false,
    staleTime: 0,
  });
  if (detail.isPending && connected)
    return <Loading label="Reading the current customer retention policy…" />;
  if (!detail.data)
    return (
      <Notice error retry={connected ? () => void detail.refetch() : undefined}>
        {controlError(detail.error, 'read the customer retention policy')}
      </Notice>
    );
  return (
    <CustomerRetentionForm
      api={api}
      device={device}
      connected={connected && !detail.isFetching && !detail.isError}
      customer={customer}
      policy={detail.data}
      done={done}
    />
  );
}

function CustomerRetentionForm({
  api,
  device,
  connected,
  customer,
  policy,
  done,
}: Scope & { customer: RevenueCustomer; policy: RevenueRetentionPolicy; done: () => void }) {
  const [error, setError] = useState('');
  const save = useRevenueWrite(
    (body: Parameters<WorkspaceApi['updateRevenueCustomerRetention']>[2]) =>
      api.updateRevenueCustomerRetention(customer.id, customer.record_mode, body),
    done
  );
  return (
    <form
      className="space-y-4"
      onSubmit={event => {
        event.preventDefault();
        setError('');
        if (!connected || save.isPending || save.uncertain) return;
        const raw = String(new FormData(event.currentTarget).get('source_retention_days') ?? '');
        const days = Number(raw);
        if (!/^\d+$/.test(raw) || !Number.isSafeInteger(days) || days < 1 || days > 7) {
          setError('Choose 1–7 whole days for generated source copies.');
          return;
        }
        save.submit({
          requester_device_id: device,
          source_retention_days: days,
          expected_revision: policy.revision,
          expected_policy_digest: policy.policy_digest,
        });
      }}
    >
      <h3 className="text-sm font-semibold">{customer.name}</h3>
      <RetentionPolicyReview value={policy} />
      <Notice>
        Saving changes the policy used by future proposals and newly reviewed revisions. Existing
        approved proposals and accepted jobs keep their exact frozen policy.
      </Notice>
      <fieldset disabled={save.isPending || save.uncertain}>
        <Field
          label="Source retention for future proposals (days)"
          name="source_retention_days"
          type="number"
          min={1}
          max={7}
          step="1"
          value={String(policy.source_retention_days)}
        />
      </fieldset>
      <FormActions
        {...save}
        pending={save.isPending}
        connected={connected}
        localError={error}
        label="Save future retention policy"
      />
    </form>
  );
}

export function JobDataControls(props: Scope & { job: RevenueJob; support: RevenueJobSupport }) {
  return (
    <JobControls
      key={`${props.device}:${props.job.id}:${props.job.customer_id}:${props.job.record_mode}`}
      {...props}
    />
  );
}

function JobControls({
  api,
  device,
  connected,
  job,
  support,
}: Scope & { job: RevenueJob; support: RevenueJobSupport }) {
  const [cleanupError, setCleanupError] = useState('');
  const cleanup = useRevenueWrite(
    (body: Parameters<WorkspaceApi['cleanupRevenueJobSource']>[1]) =>
      api.cleanupRevenueJobSource(job.id, body),
    () => {
      void support.retention.refetch();
    }
  );
  const candidate = support.retention.data;
  const retention =
    candidate?.customer_id === job.customer_id &&
    candidate.record_mode === job.record_mode &&
    candidate.job_id === job.id
      ? candidate
      : undefined;
  const validRetention = support.retentionCurrent(job);
  const cleanupAllowed =
    connected &&
    validRetention &&
    revenueJobIsTerminal(job.status) &&
    !!retention?.policy_digest &&
    retention.state === 'active' &&
    !cleanup.isPending &&
    !cleanup.uncertain;
  return (
    <div className="space-y-5">
      <section
        aria-label="Job source retention"
        className="space-y-4 rounded-xl border border-white/10 p-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-semibold">Source retention and cleanup</h3>
          <button
            type="button"
            className={outline}
            disabled={!connected || support.retention.isFetching || cleanup.isPending}
            onClick={() => void support.retention.refetch()}
          >
            Check cleanup status
          </button>
        </div>
        {support.retention.isPending && connected && (
          <p role="status" className={muted}>
            Reading the job's exact retention state…
          </p>
        )}
        {support.retention.isError && (
          <Notice error>{controlError(support.retention.error, 'read job retention')}</Notice>
        )}
        {candidate && !retention && (
          <Notice error>
            The retention response does not match this exact job, customer and record mode. Refresh
            the original profile.
          </Notice>
        )}
        {retention && (
          <>
            <p className="text-xs font-semibold">{humanState(retention.state)}</p>
            {retention.policy && <RetentionPolicyReview value={retention.policy} />}
            {retention.source_expires_at && (
              <p className={muted}>
                Generated-source expiry: {formatDate(retention.source_expires_at)}
              </p>
            )}
            {!!retention.blockers.length && (
              <Notice error>
                <TextList items={retention.blockers.map(humanState)} />
              </Notice>
            )}
            {retention.cleanup_complete ? (
              <Notice>
                Registered generated source copies and task archives were logically removed.
                Customer originals, commercial review text, bounded task results and audit text,
                source hashes and filenames, independent attachments and provider/backup copies are
                not covered by this claim. Retained text may contain source excerpts.
              </Notice>
            ) : retention.state === 'cleanup_pending' ? (
              <Notice>
                Cleanup intent is recorded; removal is still pending. Review the reported blockers
                and check status again. Pending cleanup is not successful deletion.
              </Notice>
            ) : (
              !revenueJobIsTerminal(job.status) && (
                <p className={muted}>
                  Finish or cancel this job before requesting source cleanup. An active job's source
                  must remain available until task and process cleanup is confirmed.
                </p>
              )
            )}
            {retention.receipts && Object.keys(retention.receipts).length > 0 && (
              <details>
                <summary className="cursor-pointer text-xs">Recorded cleanup evidence</summary>
                <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs">
                  {JSON.stringify(retention.receipts, null, 2)}
                </pre>
              </details>
            )}
          </>
        )}
        {retention?.policy_digest &&
          !retention.cleanup_complete &&
          retention.state !== 'cleanup_pending' && (
            <form
              onSubmit={event => {
                event.preventDefault();
                setCleanupError('');
                if (!cleanupAllowed) return;
                if (new FormData(event.currentTarget).get('cleanup_confirmed') !== 'on') {
                  setCleanupError('Review and confirm the exact cleanup scope first.');
                  return;
                }
                cleanup.submit({
                  requester_device_id: device,
                  expected_policy_digest: retention.policy_digest!,
                });
              }}
            >
              <fieldset disabled={!cleanupAllowed}>
                <Check name="cleanup_confirmed">
                  Remove only this terminal job's registered generated copies and task archives
                  under the displayed policy. I understand this can make old execution downloads
                  unavailable and does not erase customer originals or provider backups.
                </Check>
              </fieldset>
              <FormActions
                {...cleanup}
                pending={cleanup.isPending}
                connected={cleanupAllowed || (connected && cleanup.uncertain)}
                localError={cleanupError}
                label="Request logical source cleanup"
              />
            </form>
          )}
      </section>
      <JobResearch api={api} device={device} connected={connected} job={job} support={support} />
    </div>
  );
}

function JobResearch({
  api,
  device,
  connected,
  job,
  support,
}: Scope & { job: RevenueJob; support: RevenueJobSupport }) {
  const [error, setError] = useState('');
  const request = useRevenueWrite(
    (body: Parameters<WorkspaceApi['requestRevenueJobResearch']>[2]) =>
      api.requestRevenueJobResearch(job.id, job.record_mode, body),
    () => {
      void support.research.refetch();
    }
  );
  const candidate = support.research.data;
  const research =
    candidate &&
    (!candidate.requested ||
      (candidate.job_id === job.id &&
        candidate.record_mode === job.record_mode &&
        candidate.proposal_digest === job.acceptance_evidence.accepted_payload_digest))
      ? candidate
      : undefined;
  const allowed =
    connected &&
    support.researchCurrent(job) &&
    support.retentionCurrent(job) &&
    support.retention.data!.execution_allowed &&
    !research?.requested &&
    !job.task_id &&
    job.attempts === 0 &&
    ['accepted', 'needs_review'].includes(job.status) &&
    !request.isPending &&
    !request.uncertain;
  return (
    <section
      aria-label="Job public-source research"
      className="space-y-4 rounded-xl border border-white/10 p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-semibold">Optional public-source research</h3>
        <button
          type="button"
          className={outline}
          disabled={!connected || support.research.isFetching || request.isPending}
          onClick={() => void support.research.refetch()}
        >
          Check research status
        </button>
      </div>
      <p className={muted}>
        Enter your own public GitHub repositories and a public-source question before the first
        development attempt. No customer source, credentials or marketplace results belong here.
        Requesting research makes it a required dependency for this job; the question and repository
        scope cannot be silently changed.
      </p>
      {support.research.isPending && connected && (
        <p role="status" className={muted}>
          Reading this job's research state…
        </p>
      )}
      {support.research.isError && (
        <Notice error>{controlError(support.research.error, 'read job research')}</Notice>
      )}
      {candidate && !research && (
        <Notice error>
          The research response does not match this exact accepted proposal and record mode. Refresh
          the original profile.
        </Notice>
      )}
      {research?.requested ? (
        <>
          <p className="text-xs font-semibold">
            {humanState(research.state)} · Required before development
          </p>
          <p className="whitespace-pre-wrap break-words text-xs">{research.question}</p>
          <TextList items={research.repositories} />
          <p className={muted}>
            {research.reads}/{research.max_reads} source reads · {research.max_reads_per_task} per
            task · Expires {formatDate(research.expires_at)}
          </p>
          {research.task_id && (
            <a className={outline} href={taskHref(research.task_id)}>
              Inspect research task and children
            </a>
          )}
          {research.children?.map(child => (
            <div key={child.task_id} className="space-y-1 text-xs">
              <a className="underline" href={taskHref(child.task_id)}>
                {child.agent_identity}
              </a>{' '}
              · {humanState(child.task_state)}
              <p className={muted}>{child.progress_summary}</p>
            </div>
          ))}
          {research.packet_digest && (
            <p className={`break-all ${muted}`}>
              Server-sealed packet SHA-256: {research.packet_digest}
            </p>
          )}
          {research.packet && (
            <details>
              <summary className="cursor-pointer text-xs">Attributed research packet</summary>
              <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words text-xs">
                {JSON.stringify(research.packet, null, 2)}
              </pre>
            </details>
          )}
        </>
      ) : (
        research && (
          <form
            className="space-y-3"
            onSubmit={event => {
              event.preventDefault();
              setError('');
              if (!allowed) return;
              const data = new FormData(event.currentTarget);
              const question = String(data.get('question') ?? '').trim();
              const repositories = lines(String(data.get('repositories') ?? ''));
              if (
                !question ||
                question.length > 500 ||
                /https?:\/\//i.test(question) ||
                Array.from(question).some(
                  char => char.charCodeAt(0) < 32 && !['\n', '\t'].includes(char)
                )
              ) {
                setError(
                  'Enter a 1–500 character public-source question without embedded URLs or control characters.'
                );
                return;
              }
              if (
                !repositories.length ||
                repositories.length > 5 ||
                new Set(repositories.map(url => url.toLowerCase())).size !== repositories.length ||
                repositories.some(url => !revenueResearchRepository.safeParse(url).success)
              ) {
                setError(
                  'Enter 1–5 distinct canonical https://github.com/owner/repository URLs, one per line.'
                );
                return;
              }
              request.submit({
                requester_device_id: device,
                expected_proposal_digest: job.acceptance_evidence.accepted_payload_digest,
                question,
                repositories,
              });
            }}
          >
            <fieldset disabled={!allowed} className="space-y-3">
              <TextField
                label="Public-source research question"
                name="question"
                rows={3}
                hint="No customer source or secrets. At most 500 characters; put URLs only in the repository list."
              />
              <TextField
                label="Owner-selected public GitHub repositories"
                name="repositories"
                rows={3}
                hint="1–5 canonical repository URLs, one per line; no files, branches, query parameters or marketplace data."
              />
            </fieldset>
            <FormActions
              {...request}
              pending={request.isPending}
              connected={allowed || (connected && request.uncertain)}
              localError={error}
              label="Request bounded public research"
            />
          </form>
        )
      )}
      <p className={muted}>
        The existing research and independent verification children have at most 30 reads total, 12
        per task and 30 minutes. Matching pinned source receipts establish provenance, not model
        correctness or customer test success. There is no customer-file access, automatic
        marketplace import or extra execution authority.
      </p>
    </section>
  );
}
