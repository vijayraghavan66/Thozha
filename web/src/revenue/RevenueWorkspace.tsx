import { useState, type ReactNode } from 'react';
import { useIsMutating, useQuery, useQueryClient } from '@tanstack/react-query';
import type { WorkspaceApi } from '../api/client';
import type { PairedDevice } from '../api/control';
import type {
  RevenueDashboard,
  RevenueCustomer,
  RevenueEntityKind,
  RevenueJob,
  RevenueMode,
  RevenueProposal,
  RevenueReviewEntity,
} from '../api/revenue';
import { Chip, Head, Loading, Modal, Notice, Panel, Stat } from '../components/ui';
import { field, formatDate, muted, outline, solid } from '../components/styles';
import { ApprovalReview } from '../pages/Approvals';
import { DevicePicker } from '../pages/DevicePicker';
import { approvalsKey, controlError, taskHref, tasksKey, useDevices } from '../pages/controlState';
import {
  AcceptedJobForm,
  CustomerForm,
  DeliveryForm,
  LedgerForm,
  OpportunityForm,
  PolicyForm,
  ProposalForm,
  ReceiptForm,
} from './RevenueForms';
import { Detail, FormActions, TextList } from './RevenueFields';
import { RevenueReviewContent } from './RevenueReviewContent';
import { ProposalAttachmentDownloads } from './ProposalAttachments';
import { humanState, money } from './format';
import { useRevenueWrite } from './useRevenueWrite';
import { UpworkSearch } from './UpworkSearch';
import { LedgerReview } from './LedgerReview';
import { CustomerRetentionControl, JobDataControls } from './RevenueDataControls';
import { revenueJobIsTerminal, useRevenueJobSupport } from './useRevenueJobSupport';

const tabs = [
  'Overview',
  'Opportunities',
  'Proposals',
  'Customers',
  'Jobs',
  'Deliverables',
  'Approvals',
  'Finance',
  'Activity',
] as const;
type Tab = (typeof tabs)[number];
type Filter = RevenueMode | 'all';
type Dialog =
  | { kind: 'customer' | 'opportunity' | 'ledger' | 'policy' }
  | { kind: 'proposal-form'; opportunity: string; current?: RevenueProposal }
  | { kind: 'review'; entityKind: RevenueEntityKind; id: string }
  | { kind: 'approval'; id: string }
  | { kind: 'job'; id: string }
  | { kind: 'ledger-review'; id: string }
  | { kind: 'customer-retention'; customer: RevenueCustomer }
  | { kind: 'accept'; proposal: RevenueProposal }
  | { kind: 'receipt'; entityKind: RevenueEntityKind; entity: RevenueReviewEntity }
  | { kind: 'delivery'; job: RevenueJob; recipient?: string };

function RecordMode({ mode }: { mode: RevenueMode }) {
  return <Chip>{mode === 'test' ? 'TEST · EXCLUDED FROM ACTUALS' : 'LIVE'}</Chip>;
}
function Empty({ children }: { children: ReactNode }) {
  return (
    <p className={`rounded-xl border border-dashed border-white/15 p-5 ${muted}`}>{children}</p>
  );
}
function Section({
  title,
  children,
  action,
}: {
  title: string;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <Panel cls="min-w-0 p-5 sm:p-6">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-sm font-semibold">{title}</h2>
        {action}
      </div>
      {children}
    </Panel>
  );
}
function RecordCard({
  title,
  children,
  status,
  mode,
  action,
}: {
  title: string;
  children?: ReactNode;
  status?: string;
  mode: RevenueMode;
  action?: ReactNode;
}) {
  return (
    <article className="min-w-0 space-y-3 rounded-2xl border border-white/10 bg-white/[.025] p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h3 className="min-w-0 break-words text-sm font-semibold">{title}</h3>
        <div className="flex flex-wrap gap-2">
          {status && <Chip>{humanState(status)}</Chip>}
          <RecordMode mode={mode} />
        </div>
      </div>
      {children}
      {action && <div className="flex flex-wrap gap-2">{action}</div>}
    </article>
  );
}

export default function RevenueWorkspace({
  api,
  connected,
}: {
  api: WorkspaceApi;
  connected: boolean;
}) {
  const devices = useDevices(api, connected);
  const [selected, select] = useState('');
  const mapped = devices.data?.devices ?? [];
  const device = mapped.some(item => item.device_id === selected)
    ? selected
    : mapped.length === 1
      ? mapped[0].device_id
      : '';
  return (
    <div className="space-y-6">
      <Head
        label="INDEPENDENT CUSTOMER WORK"
        title="Revenue Mode"
        desc="Prepare supported customer jobs, review exact commitments and track evidence-backed income. Your personal assistant remains available in AI Workspace."
      />
      <div className="max-w-md">
        <DevicePicker
          label="Business requester device"
          devices={mapped}
          value={device}
          change={select}
          disabled={!connected}
        />
      </div>
      {devices.isPending && connected && <Loading label="Loading mapped requester devices…" />}
      {devices.isError && (
        <Notice error retry={() => void devices.refetch()}>
          {controlError(devices.error, 'load requester devices')}
        </Notice>
      )}
      {!connected && (
        <Notice error>Reconnect your Web session before changing business records.</Notice>
      )}
      {!device && !devices.isPending && (
        <Empty>
          Choose an active mapped device to open its Revenue records. Pair a device in Device Hub if
          none is available.
        </Empty>
      )}
      {device && (
        <RevenueScope
          key={device}
          api={api}
          device={device}
          devices={mapped}
          connected={connected}
        />
      )}
    </div>
  );
}

function RevenueScope({
  api,
  device,
  devices,
  connected,
}: {
  api: WorkspaceApi;
  device: string;
  devices: PairedDevice[];
  connected: boolean;
}) {
  const cache = useQueryClient();
  const pendingWrites = useIsMutating({
    mutationKey: ['revenue-write'],
    predicate: mutation =>
      (mutation.state.variables as { requester_device_id?: string } | undefined)
        ?.requester_device_id === device,
  });
  const [tab, setTab] = useState<Tab>('Overview');
  const [filter, setFilter] = useState<Filter>('all');
  const [dialog, setDialog] = useState<Dialog>();
  const dashboard = useQuery({
    queryKey: ['revenue', device, 'dashboard'],
    queryFn: ({ signal }) => api.revenueDashboard(device, signal),
    enabled: connected,
    refetchInterval: connected ? 15000 : false,
    retry: false,
  });
  function refresh() {
    void cache.invalidateQueries({ queryKey: ['revenue', device] });
    void cache.invalidateQueries({ queryKey: approvalsKey });
    void cache.invalidateQueries({ queryKey: tasksKey });
  }
  function done() {
    refresh();
    setDialog(undefined);
  }
  const data = dashboard.data;
  if (!data)
    return (
      <>
        {dashboard.isPending && connected && <Loading label="Loading Revenue workspace…" />}
        {dashboard.isError && (
          <Notice error retry={connected ? () => void dashboard.refetch() : undefined}>
            {controlError(dashboard.error, 'open Revenue Mode')}
          </Notice>
        )}
      </>
    );
  const visible = <T extends { record_mode: RevenueMode }>(items: T[]) =>
    items.filter(item => filter === 'all' || item.record_mode === filter);
  const proposals = visible(data.proposals);
  const jobs = visible(data.jobs);
  const opportunities = visible(data.opportunities).sort(
    (a, b) => b.assessment.score - a.assessment.score
  );
  const customers = visible(data.customers);
  const deliveries = visible(data.deliverables);
  const approvals = visible(data.approvals).filter(item => item.status.toLowerCase() === 'pending');
  const deadlines = visible(data.deadlines);
  const activity = visible(data.activity);
  const ledger = visible(data.ledger);
  const customerName = (id: string) =>
    data.customers.find(item => item.id === id)?.name ?? `Customer ${id.slice(0, 8)}`;
  const review = (entityKind: RevenueEntityKind, id: string) =>
    setDialog({ kind: 'review', entityKind, id });
  const formProps = { api, device, connected, done };
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className={muted}>Last server snapshot: {formatDate(data.generated_at)}</p>
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-xs">
            Records
            <select
              className={field}
              value={filter}
              onChange={event => setFilter(event.target.value as Filter)}
            >
              <option value="all">All records</option>
              <option value="live">Live records</option>
              <option value="test">Test records</option>
            </select>
          </label>
          <button
            type="button"
            className={outline}
            disabled={!connected || dashboard.isFetching}
            onClick={() => void dashboard.refetch()}
          >
            {dashboard.isFetching ? 'Refreshing…' : 'Refresh workspace'}
          </button>
        </div>
      </div>
      {dashboard.isError && (
        <Notice error>
          Showing the last saved snapshot.{' '}
          {controlError(dashboard.error, 'refresh Revenue records')}
        </Notice>
      )}
      {data.truncated && (
        <Notice>
          The server returned a bounded snapshot. Open an exact record for its current details;
          older records may be outside this list.
        </Notice>
      )}
      <nav aria-label="Revenue workspace sections" className="flex flex-wrap gap-2">
        {tabs.map(item => (
          <button
            key={item}
            type="button"
            className={tab === item ? solid : outline}
            aria-pressed={tab === item}
            onClick={() => setTab(item)}
          >
            {item}
            {item === 'Approvals' && approvals.length ? ` (${approvals.length})` : ''}
          </button>
        ))}
      </nav>

      {tab === 'Overview' && (
        <>
          <FinancialSummary data={data} />
          <div className="grid gap-5 xl:grid-cols-2">
            <Section
              title="Next decisions"
              action={
                <button className={outline} type="button" onClick={() => setTab('Approvals')}>
                  Open approvals
                </button>
              }
            >
              <div className="grid gap-3 sm:grid-cols-3">
                <SummaryCount label="Opportunities" count={opportunities.length} />
                <SummaryCount label="Pending approvals" count={approvals.length} />
                <SummaryCount
                  label="Active jobs"
                  count={
                    jobs.filter(
                      item =>
                        !['completed', 'cancelled', 'delivered', 'failed'].includes(
                          item.status.toLowerCase()
                        )
                    ).length
                  }
                />
              </div>
              <div className="mt-5 flex flex-wrap gap-2">
                <button
                  type="button"
                  className={solid}
                  disabled={!connected}
                  onClick={() => setDialog({ kind: 'customer' })}
                >
                  Add customer
                </button>
                <button
                  type="button"
                  className={outline}
                  disabled={!connected || !data.customers.length}
                  onClick={() => setDialog({ kind: 'opportunity' })}
                >
                  Add opportunity
                </button>
              </div>
              <p className={`mt-3 ${muted}`}>
                Manual intake is available. The Opportunities section also offers an explicit search
                through an authorized Upwork profile when configured. External submission is
                disabled.
              </p>
            </Section>
            <Section title="Upcoming deadlines">
              {deadlines.length ? (
                <div className="space-y-3">
                  {deadlines.slice(0, 8).map(item => (
                    <button
                      key={item.job_id}
                      type="button"
                      className="block w-full rounded-xl border border-white/10 p-3 text-left"
                      onClick={() => setDialog({ kind: 'job', id: item.job_id })}
                    >
                      <span className="text-xs font-semibold">{item.title}</span>
                      <span className={`mt-1 block ${muted}`}>
                        {formatDate(item.deadline_at)} · {item.overdue ? 'Overdue' : 'Upcoming'} ·{' '}
                        {item.record_mode}
                      </span>
                    </button>
                  ))}
                </div>
              ) : (
                <Empty>No recorded job deadlines.</Empty>
              )}
            </Section>
            <ServicePolicy
              data={data}
              openPolicy={() => setDialog({ kind: 'policy' })}
              connected={connected}
            />
            <OperationalHealth data={data} />
          </div>
        </>
      )}

      {tab === 'Opportunities' && (
        <>
          <UpworkSearch api={api} device={device} connected={connected} />
          <Section
            title="Ranked opportunities"
            action={
              <button
                type="button"
                className={solid}
                disabled={!connected || !data.customers.length}
                onClick={() => setDialog({ kind: 'opportunity' })}
              >
                Add opportunity
              </button>
            }
          >
            <p className={`mb-4 ${muted}`}>
              Ranked by the server's service-fit assessment. Forecast profit is an estimate and is
              excluded from actual income.
            </p>
            <div className="space-y-4">
              {opportunities.map((item, index) => (
                <RecordCard
                  key={item.id}
                  title={`${index + 1}. ${item.title}`}
                  mode={item.record_mode}
                  status={item.status}
                  action={
                    <button
                      className={outline}
                      type="button"
                      disabled={!connected || !item.assessment.eligible}
                      onClick={() => setDialog({ kind: 'proposal-form', opportunity: item.id })}
                    >
                      Prepare proposal
                    </button>
                  }
                >
                  <p className={muted}>
                    {customerName(item.customer_id)} · Score {item.assessment.score} ·{' '}
                    {item.assessment.eligible
                      ? 'Within supported service limits'
                      : 'Needs review / unsupported'}
                  </p>
                  <p className="whitespace-pre-wrap text-xs leading-6">{item.description}</p>
                  <dl className="grid gap-3 sm:grid-cols-3">
                    <Detail label="Customer budget">{money(item.budget_minor, 'INR')}</Detail>
                    <Detail label="Forecast profit">
                      {money(item.assessment.forecast_profit_minor, 'INR')}
                    </Detail>
                    <Detail label="Deadline">{formatDate(item.deadline_at)}</Detail>
                  </dl>
                  <div className={muted}>
                    <TextList
                      items={item.assessment.reasons}
                      empty="No additional assessment reasons."
                    />
                  </div>
                </RecordCard>
              ))}
            </div>
            {!opportunities.length && (
              <Empty>
                No opportunities in this view. Add a customer, then enter a request manually for
                assessment.
              </Empty>
            )}
          </Section>
        </>
      )}

      {tab === 'Customers' && (
        <Section
          title="Customers"
          action={
            <button
              className={solid}
              type="button"
              disabled={!connected}
              onClick={() => setDialog({ kind: 'customer' })}
            >
              Add customer
            </button>
          }
        >
          <div className="grid gap-4 lg:grid-cols-2">
            {customers.map(item => (
              <RecordCard
                key={item.id}
                title={item.name}
                mode={item.record_mode}
                action={
                  <button
                    type="button"
                    className={outline}
                    disabled={!connected}
                    onClick={() => setDialog({ kind: 'customer-retention', customer: item })}
                  >
                    Review source retention
                  </button>
                }
              >
                <p className="break-words text-xs">{item.contact}</p>
                <p className={muted}>
                  {humanState(item.source)} · Created {formatDate(item.created_at)}
                </p>
              </RecordCard>
            ))}
          </div>
          {!customers.length && (
            <Empty>
              No customers in this view. Saving a customer record never sends a message.
            </Empty>
          )}
        </Section>
      )}

      {tab === 'Proposals' && (
        <Section
          title="Proposals"
          action={
            <button className={outline} type="button" onClick={() => setTab('Opportunities')}>
              Choose an opportunity
            </button>
          }
        >
          <div className="space-y-4">
            {proposals.map(item => (
              <RecordCard
                key={item.id}
                title={item.job_reference || `Proposal for ${customerName(item.customer_id)}`}
                mode={item.record_mode}
                status={item.status}
                action={
                  <button
                    className={outline}
                    type="button"
                    onClick={() => review('proposals', item.id)}
                  >
                    Review exact proposal
                  </button>
                }
              >
                <p className={muted}>
                  {customerName(item.customer_id)} · {money(item.amount_minor, 'INR')} · Revision{' '}
                  {item.revision} · Due {formatDate(item.deadline_at)}
                </p>
                <p className="line-clamp-3 whitespace-pre-wrap text-xs leading-6">{item.scope}</p>
              </RecordCard>
            ))}
          </div>
          {!proposals.length && (
            <Empty>
              No proposals in this view. Prepare one from an eligible opportunity; approval never
              sends it automatically.
            </Empty>
          )}
        </Section>
      )}

      {tab === 'Jobs' && (
        <Section title="Accepted customer jobs">
          <p className={`mb-4 ${muted}`}>
            Jobs require a current approved proposal and evidence of customer acceptance. Execution
            uses only a configured isolated customer workspace.
          </p>
          <div className="space-y-4">
            {jobs.map(item => (
              <RecordCard
                key={item.id}
                title={item.title}
                status={item.status}
                mode={item.record_mode}
                action={
                  <>
                    <button
                      className={outline}
                      type="button"
                      onClick={() => setDialog({ kind: 'job', id: item.id })}
                    >
                      Open job
                    </button>
                    {item.task_id && (
                      <a className={outline} href={taskHref(item.task_id)}>
                        View execution task
                      </a>
                    )}
                  </>
                }
              >
                <p className={muted}>
                  {customerName(item.customer_id)} · {money(item.amount_minor, 'INR')} · Due{' '}
                  {formatDate(item.deadline_at)} · Attempts {item.attempts}/{item.max_attempts}
                </p>
                {!!item.blockers.length && (
                  <div className={muted}>
                    <TextList items={item.blockers} />
                  </div>
                )}
              </RecordCard>
            ))}
          </div>
          {!jobs.length && (
            <Empty>
              No accepted jobs in this view. Open an approved proposal to record actual customer
              acceptance, or clearly labeled simulated acceptance for a test.
            </Empty>
          )}
        </Section>
      )}

      {tab === 'Deliverables' && (
        <Section title="Evidence-backed deliverables">
          <div className="space-y-4">
            {deliveries.map(item => (
              <RecordCard
                key={item.id}
                title={`Delivery to ${item.recipient}`}
                mode={item.record_mode}
                status={item.status}
                action={
                  <button
                    className={outline}
                    type="button"
                    onClick={() => review('deliveries', item.id)}
                  >
                    Review exact delivery
                  </button>
                }
              >
                <p className={muted}>
                  {customerName(item.customer_id)} · Revision {item.revision} ·{' '}
                  {item.attachments.length} attachments
                </p>
                <p className={`break-all ${muted}`}>Candidate SHA-256: {item.candidate_digest}</p>
              </RecordCard>
            ))}
          </div>
          {!deliveries.length && (
            <Empty>
              No prepared deliveries. A job must have real independent verification before the
              server can prepare its artifacts for review.
            </Empty>
          )}
        </Section>
      )}

      {tab === 'Approvals' && (
        <Section title="Business approvals">
          <div className="space-y-4">
            {approvals.map(item => (
              <RecordCard
                key={item.id}
                title={`${humanState(item.kind)} · revision ${item.revision}`}
                mode={item.record_mode}
                status={item.status}
                action={
                  <button
                    className={outline}
                    type="button"
                    disabled={!connected}
                    onClick={() => setDialog({ kind: 'approval', id: item.id })}
                  >
                    Review exact approval
                  </button>
                }
              >
                <p className={muted}>Expires {formatDate(item.expires_at)}</p>
                <p className={`break-all ${muted}`}>Operation SHA-256: {item.operation_digest}</p>
              </RecordCard>
            ))}
          </div>
          {!approvals.length && (
            <Empty>
              No pending business approvals. Proposal and delivery reviews create exact, expiring
              approvals through the existing Supervisor.
            </Empty>
          )}
        </Section>
      )}

      {tab === 'Finance' && (
        <>
          <FinancialSummary data={data} />
          <Section
            title="Financial ledger"
            action={
              <button
                className={solid}
                type="button"
                disabled={!connected}
                onClick={() => setDialog({ kind: 'ledger' })}
              >
                Add financial record
              </button>
            }
          >
            <p className={`mb-4 ${muted}`}>
              Actual totals use live, owner-verified source evidence. Unverified and test entries do
              not contribute. These are recorded observations, not automatically fetched provider or
              bank balances.
            </p>
            <div className="space-y-4">
              {ledger.map(item => (
                <RecordCard
                  key={item.id}
                  title={`${humanState(item.kind)} · ${money(item.amount_minor, 'INR')}`}
                  mode={item.record_mode}
                  status={item.status === 'confirmed' ? 'owner_verified_evidence' : 'unverified'}
                  action={
                    item.status === 'unverified' && (
                      <button
                        type="button"
                        className={outline}
                        disabled={!connected}
                        onClick={() => setDialog({ kind: 'ledger-review', id: item.id })}
                      >
                        Confirm evidence
                      </button>
                    )
                  }
                >
                  <p className={muted}>
                    {formatDate(item.occurred_at)}
                    {item.job_id ? ` · Job ${item.job_id.slice(0, 8)}` : ''}
                  </p>
                  {item.note && <p className="whitespace-pre-wrap text-xs">{item.note}</p>}
                  {item.evidence_reference && (
                    <p className={`break-words ${muted}`}>Evidence: {item.evidence_reference}</p>
                  )}
                  {item.evidence_sha256 && (
                    <p className={`break-all ${muted}`}>SHA-256: {item.evidence_sha256}</p>
                  )}
                </RecordCard>
              ))}
            </div>
            {!ledger.length && (
              <Empty>No ledger entries in this view. No revenue or bank balance is assumed.</Empty>
            )}
          </Section>
        </>
      )}

      {tab === 'Activity' && (
        <Section title="Business activity history">
          {activity.length ? (
            <ol className="divide-y divide-white/10">
              {activity.map(item => (
                <li key={item.id} className="py-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <b className="text-xs">{item.summary}</b>
                    <RecordMode mode={item.record_mode} />
                  </div>
                  <p className={`mt-2 ${muted}`}>
                    {humanState(item.event)} · {formatDate(item.created_at)}
                  </p>
                </li>
              ))}
            </ol>
          ) : (
            <Empty>No recorded business activity.</Empty>
          )}
        </Section>
      )}

      {dialog?.kind === 'approval' && (
        <ApprovalReview
          key={dialog.id}
          api={api}
          id={dialog.id}
          devices={devices}
          connected={connected}
          expectedRequesterDeviceId={device}
          close={done}
        />
      )}
      {dialog && dialog.kind !== 'approval' && (
        <Modal
          title={dialogTitle(dialog)}
          close={() => setDialog(undefined)}
          locked={pendingWrites > 0}
          cls="max-w-[900px]"
        >
          {dialog.kind === 'customer' && <CustomerForm {...formProps} />}
          {dialog.kind === 'customer-retention' && (
            <CustomerRetentionControl {...formProps} customer={dialog.customer} />
          )}
          {dialog.kind === 'opportunity' && (
            <OpportunityForm {...formProps} customers={data.customers} service={data.service} />
          )}
          {dialog.kind === 'ledger' && <LedgerForm {...formProps} jobs={data.jobs} />}
          {dialog.kind === 'ledger-review' && <LedgerReview {...formProps} id={dialog.id} />}
          {dialog.kind === 'policy' && <PolicyForm {...formProps} />}
          {dialog.kind === 'accept' && (
            <AcceptedJobForm {...formProps} proposal={dialog.proposal} />
          )}
          {dialog.kind === 'receipt' && (
            <ReceiptForm {...formProps} kind={dialog.entityKind} entity={dialog.entity} />
          )}
          {dialog.kind === 'delivery' && (
            <DeliveryForm {...formProps} job={dialog.job} recipient={dialog.recipient} />
          )}
          {dialog.kind === 'proposal-form' && (
            <ProposalEditor
              {...formProps}
              data={data}
              opportunityId={dialog.opportunity}
              current={dialog.current}
            />
          )}
          {dialog.kind === 'review' && (
            <EntityReview
              {...formProps}
              id={dialog.id}
              kind={dialog.entityKind}
              refresh={refresh}
              open={setDialog}
            />
          )}
          {dialog.kind === 'job' && (
            <JobReview
              {...formProps}
              id={dialog.id}
              data={data}
              refresh={refresh}
              open={setDialog}
            />
          )}
        </Modal>
      )}
    </div>
  );
}

function dialogTitle(dialog: Exclude<Dialog, { kind: 'approval' }>) {
  switch (dialog.kind) {
    case 'customer':
      return 'Add customer';
    case 'customer-retention':
      return 'Review customer source retention';
    case 'opportunity':
      return 'Assess a manual opportunity';
    case 'ledger':
      return 'Record financial evidence';
    case 'ledger-review':
      return 'Confirm exact financial evidence';
    case 'policy':
      return 'Review paid-work requirements';
    case 'proposal-form':
      return dialog.current ? 'Revise the exact proposal' : 'Prepare a proposal';
    case 'review':
      return dialog.entityKind === 'proposals' ? 'Review exact proposal' : 'Review exact delivery';
    case 'job':
      return 'Customer job and execution';
    case 'accept':
      return 'Record customer acceptance';
    case 'receipt':
      return 'Record provider receipt';
    case 'delivery':
      return 'Prepare verified delivery';
  }
}

function SummaryCount({ label, count }: { label: string; count: number }) {
  return (
    <div className="rounded-xl border border-white/10 p-3">
      <p className="text-xl font-semibold">{count}</p>
      <p className={muted}>{label}</p>
    </div>
  );
}
function FinancialSummary({ data }: { data: RevenueDashboard }) {
  const m = data.metrics;
  const progress = Math.max(0, Math.min(m.weekly_profit_minor, m.weekly_target_minor));
  return (
    <div className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Stat
          label="WEEKLY PROFIT BEFORE TAX"
          value={money(m.weekly_profit_minor, 'INR')}
          detail={`Revenue ${money(m.weekly_revenue_minor, 'INR')} · Expenses ${money(m.weekly_expenses_minor, 'INR')}`}
        />
        <Stat
          label="MONTHLY PROFIT BEFORE TAX"
          value={money(m.monthly_profit_minor, 'INR')}
          detail={`Revenue ${money(m.monthly_revenue_minor, 'INR')} · Expenses ${money(m.monthly_expenses_minor, 'INR')}`}
        />
        <Stat
          label="FORECAST PROFIT"
          value={money(m.forecast_profit_minor, 'INR')}
          detail="Estimate only; excluded from actual profit."
        />
        <Stat
          label="PENDING CUSTOMER PAYMENTS"
          value={money(m.pending_payment_minor, 'INR')}
          detail="Agreed amounts still awaiting recorded payment."
        />
      </div>
      <Panel cls="p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-sm font-semibold">
            Weekly target: {money(m.weekly_target_minor, 'INR')}
          </h2>
          <p className={muted}>
            {data.metrics.test_record_count} test records excluded from actuals
          </p>
        </div>
        <progress
          aria-label="Confirmed weekly profit toward the target"
          className="mt-4 h-2 w-full accent-[#d7d9df]"
          value={progress}
          max={Math.max(1, m.weekly_target_minor)}
        />
        <p className={`mt-3 ${muted}`}>
          Live, owner-verified source records only. Bank credits recorded:{' '}
          {money(m.confirmed_bank_credits_minor, 'INR')}. Available funds:{' '}
          {m.available_funds_minor === null
            ? 'No verified balance snapshot'
            : `${money(m.available_funds_minor, 'INR')} (owner-verified snapshot)`}
          .
        </p>
      </Panel>
    </div>
  );
}
function OperationalHealth({ data }: { data: RevenueDashboard }) {
  return (
    <Section title="Operational health">
      <div className="space-y-4">
        {Object.entries(data.health).map(([name, item]) => (
          <div key={name}>
            <div className="flex flex-wrap justify-between gap-2">
              <b className="text-xs">{humanState(name)}</b>
              <Chip>{humanState(item.status)}</Chip>
            </div>
            <p className={`mt-1 ${muted}`}>{item.message}</p>
          </div>
        ))}
      </div>
    </Section>
  );
}
function ServicePolicy({
  data,
  openPolicy,
  connected,
}: {
  data: RevenueDashboard;
  openPolicy: () => void;
  connected: boolean;
}) {
  const s = data.service;
  return (
    <Section title={s.name}>
      <dl className="grid gap-3 sm:grid-cols-2">
        <Detail label="Supported scope">
          {s.max_files} files · {(s.max_total_bytes / 1024).toFixed(0)} KiB total ·{' '}
          {(s.max_file_bytes / 1024).toFixed(0)} KiB per file
        </Detail>
        <Detail label="Execution limits">
          {s.max_duration_seconds / 60} minutes · {s.max_repair_attempts} repair attempts
        </Detail>
        <Detail label="Minimum forecast profit">{money(s.minimum_profit_minor, 'INR')}</Detail>
        <Detail label="Trusted test command">{s.test_command}</Detail>
        <Detail label="Supported dependencies">
          <TextList items={s.dependencies} />
        </Detail>
      </dl>
      {!!s.limitations.length && (
        <div className={`mt-3 ${muted}`}>
          <TextList items={s.limitations} />
        </div>
      )}
      <div className="mt-4">
        <Chip>
          {data.policy.employment_review_confirmed
            ? 'OWNER REVIEW RECORDED'
            : 'PAID-WORK REVIEW REQUIRED'}
        </Chip>
      </div>
      <button
        type="button"
        className={`${outline} mt-3`}
        disabled={!connected}
        onClick={openPolicy}
      >
        Review employment, contract and data obligations
      </button>
    </Section>
  );
}

type ScopedProps = { api: WorkspaceApi; device: string; connected: boolean; done: () => void };
function ProposalEditor({
  api,
  device,
  connected,
  done,
  data,
  opportunityId,
  current,
}: ScopedProps & { data: RevenueDashboard; opportunityId: string; current?: RevenueProposal }) {
  const opportunity = useQuery({
    queryKey: ['revenue', device, 'opportunity', opportunityId],
    queryFn: ({ signal }) => api.revenueOpportunity(opportunityId, device, signal),
    enabled: connected,
    retry: false,
  });
  if (opportunity.isPending) return <Loading label="Loading current opportunity…" />;
  if (opportunity.isError)
    return (
      <Notice error retry={() => void opportunity.refetch()}>
        {controlError(opportunity.error, 'read the opportunity')}
      </Notice>
    );
  return (
    <ProposalForm
      api={api}
      device={device}
      connected={connected}
      done={done}
      opportunity={opportunity.data}
      customer={data.customers.find(item => item.id === opportunity.data.customer_id)}
      current={current}
    />
  );
}

function EntityReview({
  api,
  device,
  connected,
  id,
  kind,
  refresh,
  open,
}: ScopedProps & {
  id: string;
  kind: RevenueEntityKind;
  refresh: () => void;
  open: (dialog: Dialog) => void;
}) {
  const detail = useQuery({
    queryKey: ['revenue', device, kind, id],
    queryFn: ({ signal }): Promise<RevenueReviewEntity> =>
      kind === 'proposals'
        ? api.revenueProposal(id, device, signal)
        : api.revenueDelivery(id, device, signal),
    enabled: connected,
    staleTime: 0,
    retry: false,
  });
  const [reason, setReason] = useState('');
  const request = useRevenueWrite(
    (body: Parameters<WorkspaceApi['requestRevenueApproval']>[2]) =>
      api.requestRevenueApproval(kind, id, body),
    result => {
      refresh();
      open({ kind: 'approval', id: result.approval.id });
    }
  );
  const changes = useRevenueWrite(
    (body: Parameters<WorkspaceApi['requestRevenueChanges']>[2]) =>
      api.requestRevenueChanges(kind, id, body),
    () => {
      refresh();
      void detail.refetch();
      setReason('');
    }
  );
  const entity = detail.data;
  if (detail.isPending && connected)
    return <Loading label="Loading the complete immutable review…" />;
  if (!entity)
    return (
      <Notice error retry={connected ? () => void detail.refetch() : undefined}>
        {controlError(detail.error, 'read the exact review')}
      </Notice>
    );
  const pending = request.isPending || changes.isPending;
  const current = connected && !detail.isFetching && !detail.isError && !pending;
  const revision = {
    requester_device_id: device,
    expected_revision: entity.revision,
    expected_payload_digest: entity.payload_digest,
  };
  const proposal = 'opportunity_id' in entity ? entity : undefined;
  return (
    <div className="space-y-5">
      {detail.isError && (
        <Notice error retry={() => void detail.refetch()}>
          The current revision could not be refreshed. Decisions are disabled.
        </Notice>
      )}
      <div className="flex flex-wrap gap-2">
        <RecordMode mode={entity.record_mode} />
        <Chip>{humanState(entity.status)}</Chip>
        <Chip>Revision {entity.revision}</Chip>
      </div>
      <RevenueReviewContent review={entity} />
      {proposal && proposal.attachments.length > 0 && (
        <ProposalAttachmentDownloads
          api={api}
          device={device}
          connected={connected}
          customerId={proposal.customer_id}
          mode={proposal.record_mode}
          attachments={proposal.attachments}
        />
      )}
      {'execution_task_id' in entity && (
        <p className={muted}>
          <a className="underline" href={taskHref(entity.execution_task_id)}>
            Open execution task and verified archive downloads
          </a>
        </p>
      )}
      <p className={`break-all ${muted}`}>Payload SHA-256: {entity.payload_digest}</p>
      <Notice>
        Approval records your authorization only. This workspace does not submit a proposal, accept
        a contract or send a delivery automatically.
      </Notice>
      <div className="flex flex-wrap gap-2">
        {entity.approval_id && (
          <button
            type="button"
            className={outline}
            disabled={!current}
            onClick={() => open({ kind: 'approval', id: entity.approval_id! })}
          >
            Open bound approval
          </button>
        )}
        {proposal && (
          <button
            type="button"
            className={outline}
            disabled={!current || request.uncertain || changes.uncertain}
            onClick={() =>
              open({
                kind: 'proposal-form',
                opportunity: proposal.opportunity_id,
                current: proposal,
              })
            }
          >
            Revise proposal
          </button>
        )}
        {proposal && ['approved', 'submitted'].includes(proposal.status) && (
          <button
            type="button"
            className={outline}
            disabled={!current}
            onClick={() => open({ kind: 'accept', proposal })}
          >
            Record customer acceptance
          </button>
        )}
        {['approved', 'submitted', 'submission_unknown'].includes(entity.status) && (
          <button
            type="button"
            className={outline}
            disabled={!current}
            onClick={() => open({ kind: 'receipt', entityKind: kind, entity })}
          >
            Record provider receipt
          </button>
        )}
      </div>
      {['draft', 'rejected', 'expired'].includes(entity.status) && (
        <form
          onSubmit={event => {
            event.preventDefault();
            if (current) request.submit(revision);
          }}
        >
          <FormActions
            {...request}
            pending={request.isPending}
            connected={current}
            label="Request exact approval"
          />
        </form>
      )}
      {!['submitted', 'submission_unknown'].includes(entity.status) && (
        <form
          className="border-t border-white/10 pt-4"
          onSubmit={event => {
            event.preventDefault();
            if (current && reason.trim()) changes.submit({ ...revision, reason: reason.trim() });
          }}
        >
          <label className="block text-xs">
            Requested changes
            <textarea
              className={`${field} mt-2`}
              value={reason}
              onChange={event => setReason(event.target.value)}
              required
              maxLength={4000}
              rows={2}
              disabled={pending || changes.uncertain}
            />
          </label>
          <FormActions
            {...changes}
            pending={changes.isPending}
            connected={current && !request.uncertain}
            label="Request changes and invalidate approval"
          />
        </form>
      )}
    </div>
  );
}

function JobReview({
  api,
  device,
  connected,
  id,
  data,
  refresh,
  open,
}: ScopedProps & {
  id: string;
  data: RevenueDashboard;
  refresh: () => void;
  open: (dialog: Dialog) => void;
}) {
  const detail = useQuery({
    queryKey: ['revenue', device, 'job', id],
    queryFn: ({ signal }) => api.revenueJob(id, device, signal),
    enabled: connected,
    staleTime: 0,
    retry: false,
  });
  const [preset, setPreset] = useState('');
  const support = useRevenueJobSupport(api, device, id, connected);
  const update = () => {
    refresh();
    void detail.refetch();
  };
  const start = useRevenueWrite(
    (body: Parameters<WorkspaceApi['startRevenueJob']>[1]) => api.startRevenueJob(id, body),
    update
  );
  const cancel = useRevenueWrite(
    (body: Parameters<WorkspaceApi['cancelRevenueJob']>[1]) => api.cancelRevenueJob(id, body),
    update
  );
  const job = detail.data;
  if (detail.isPending && connected) return <Loading label="Loading current job evidence…" />;
  if (!job)
    return (
      <Notice error retry={connected ? () => void detail.refetch() : undefined}>
        {controlError(detail.error, 'read the job')}
      </Notice>
    );
  const proposal = data.proposals.find(item => item.id === job.proposal_id);
  const presets = data.workspace_presets.filter(
    item => item.customer_id === job.customer_id && item.record_mode === job.record_mode
  );
  const eligible =
    connected && !detail.isFetching && !detail.isError && !cancel.isPending && !start.isPending;
  const awaitingExecution = ['accepted', 'blocked', 'needs_review'].includes(job.status);
  const canStart =
    eligible &&
    presets.some(item => item.id === preset) &&
    awaitingExecution &&
    job.attempts < job.max_attempts &&
    support.executionAllowed(job) &&
    (job.record_mode === 'test' || data.policy.employment_review_confirmed) &&
    ['ready', 'configured_unverified'].includes(data.health.execution.status) &&
    ['ready', 'configured_unverified'].includes(data.health.worker.status);
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap gap-2">
        <RecordMode mode={job.record_mode} />
        <Chip>{humanState(job.status)}</Chip>
      </div>
      <h3 className="text-base font-semibold">{job.title}</h3>
      {detail.isError && (
        <Notice error retry={() => void detail.refetch()}>
          The current job could not be refreshed. Actions are disabled.
        </Notice>
      )}
      <dl className="grid gap-4 sm:grid-cols-2">
        <Detail label="Agreed value">{money(job.amount_minor, 'INR')}</Detail>
        <Detail label="Deadline">{formatDate(job.deadline_at)}</Detail>
        <Detail label="Repair attempts">
          {job.attempts} / {job.max_attempts}
        </Detail>
        <Detail label="Execution task">
          {job.task_id ? (
            <a className="underline" href={taskHref(job.task_id)}>
              {job.task_id}
            </a>
          ) : (
            'Not started'
          )}
        </Detail>
        <Detail label="Input revision">
          <span className="break-all">{job.input_revision ?? 'Not captured yet'}</span>
        </Detail>
        <Detail label="Candidate SHA-256">
          <span className="break-all">
            {job.candidate_digest ?? 'No verified candidate recorded'}
          </span>
        </Detail>
      </dl>
      {!!job.blockers.length && (
        <Notice error>
          <TextList items={job.blockers} />
        </Notice>
      )}
      <details>
        <summary className="cursor-pointer text-xs font-semibold">
          Customer acceptance evidence
        </summary>
        <dl className="mt-3 space-y-3">
          <Detail label="Evidence reference">{job.acceptance_evidence.reference}</Detail>
          <Detail label="Evidence SHA-256">
            <span className="break-all">{job.acceptance_evidence.sha256}</span>
          </Detail>
          <Detail label="Accepted proposal digest">
            <span className="break-all">{job.acceptance_evidence.accepted_payload_digest}</span>
          </Detail>
        </dl>
      </details>
      {awaitingExecution && job.attempts >= job.max_attempts && (
        <Notice>
          This job has reached its bounded attempt limit. Review its saved task and blockers before
          proceeding.
        </Notice>
      )}
      {awaitingExecution && job.attempts < job.max_attempts && (
        <form
          className="space-y-3 border-t border-white/10 pt-4"
          onSubmit={event => {
            event.preventDefault();
            if (canStart)
              start.submit({
                requester_device_id: device,
                workspace_preset_id: preset,
                expected_proposal_digest: job.acceptance_evidence.accepted_payload_digest,
              });
          }}
        >
          {job.task_id && (
            <Notice>
              A bounded retry requires a terminal prior task and remaining job quotas, time, and
              budget. Review or cancel an active prior task first. Starting another attempt is an
              explicit action.
            </Notice>
          )}
          <label className="block text-xs">
            Isolated customer workspace
            <select
              className={`${field} mt-2`}
              value={preset}
              onChange={event => setPreset(event.target.value)}
              required
              disabled={!eligible || start.uncertain}
            >
              <option value="">Choose a configured Revenue workspace</option>
              {presets.map(item => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
          {!presets.length && (
            <Notice>No Revenue-only workspace preset matches this customer and record mode.</Notice>
          )}
          {data.health.execution.status !== 'ready' && (
            <Notice>{data.health.execution.message}</Notice>
          )}
          {job.record_mode === 'live' && !data.policy.employment_review_confirmed && (
            <Notice>
              Record your employment, contract, tax, marketplace and customer-data review before
              executing paid work.
            </Notice>
          )}
          <FormActions
            {...start}
            pending={start.isPending}
            connected={canStart}
            label={job.task_id ? 'Start bounded retry' : 'Start isolated job execution'}
          />
        </form>
      )}
      {job.task_id && (
        <div className="flex flex-wrap gap-2">
          <a href={taskHref(job.task_id)} className={outline}>
            Inspect task and child verification
          </a>
          <button
            type="button"
            className={outline}
            disabled={!eligible || !['verified', 'delivery_prepared'].includes(job.status)}
            onClick={() => open({ kind: 'delivery', job, recipient: proposal?.recipient })}
          >
            Prepare verified delivery
          </button>
        </div>
      )}
      {!revenueJobIsTerminal(job.status) && (
        <form
          onSubmit={event => {
            event.preventDefault();
            if (eligible) cancel.submit({ requester_device_id: device });
          }}
        >
          <p className={muted}>
            Cancellation requests cleanup of the bound task. The persisted outcome can remain
            unconfirmed while a worker is unreachable.
          </p>
          <FormActions
            {...cancel}
            pending={cancel.isPending}
            connected={eligible}
            label="Request job cancellation"
          />
        </form>
      )}
      <JobDataControls
        api={api}
        device={device}
        connected={eligible && !start.uncertain && !cancel.uncertain}
        job={job}
        support={support}
      />
    </div>
  );
}
