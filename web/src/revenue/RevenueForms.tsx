import { useRef, useState, type FormEvent } from 'react';
import type { WorkspaceApi } from '../api/client';
import type {
  RevenueCustomer,
  RevenueAttachment,
  RevenueDashboard,
  RevenueEntityKind,
  RevenueJob,
  RevenueLedgerInput,
  RevenueMode,
  RevenueOpportunity,
  RevenueProposal,
  RevenueProposalPayload,
  RevenueReviewEntity,
} from '../api/revenue';
import { ledgerKind, revenueProposalPayloadSchema } from '../api/revenue';
import { field, muted, outline } from '../components/styles';
import { Notice } from '../components/ui';
import { Check, Field, FormActions, ModeField, TextField, TextList } from './RevenueFields';
import { dateInput, humanState, lines, localDeadline, minorAmount, money } from './format';
import { useRevenueWrite } from './useRevenueWrite';
import { ProposalAttachmentEditor } from './ProposalAttachments';
import { useProposalAttachments } from './useProposalAttachments';

type Props = { api: WorkspaceApi; device: string; connected: boolean; done: () => void };
const value = (data: FormData, name: string) => String(data.get(name) ?? '').trim();
const rawValue = (data: FormData, name: string) => String(data.get(name) ?? '');
function count(data: FormData, name: string, minimum = 0): number {
  const raw = value(data, name);
  const number = Number(raw);
  if (!/^\d+$/.test(raw) || !Number.isSafeInteger(number) || number < minimum)
    throw new Error('Enter a valid whole number for every size and test count.');
  return number;
}
function confirmed(data: FormData, name: string): true {
  if (data.get(name) !== 'on') throw new Error('Review and confirm every required acknowledgment.');
  return true;
}
function sha(value: string): string {
  if (!/^[0-9a-f]{64}$/.test(value))
    throw new Error('Evidence must include a lowercase 64-character SHA-256.');
  return value;
}
function formData(event: FormEvent<HTMLFormElement>) {
  event.preventDefault();
  return new FormData(event.currentTarget);
}

export function CustomerForm({ api, device, connected, done }: Props) {
  const save = useRevenueWrite(api.createRevenueCustomer, done);
  return (
    <form
      onSubmit={event => {
        const data = formData(event);
        save.submit({
          requester_device_id: device,
          name: value(data, 'name'),
          contact: value(data, 'contact'),
          source: value(data, 'source') as 'direct' | 'manual',
          record_mode: value(data, 'record_mode') as RevenueMode,
        });
      }}
    >
      <fieldset disabled={save.isPending || save.uncertain} className="space-y-4">
        <ModeField />
        <Field label="Customer name" name="name" />
        <Field
          label="Contact or customer reference"
          name="contact"
          hint="Stored for your review. Saving never sends a message."
        />
        <label className="block text-xs">
          Source
          <select name="source" className={`${field} mt-2`} defaultValue="direct">
            <option value="direct">Direct customer request</option>
            <option value="manual">Manual entry</option>
          </select>
        </label>
      </fieldset>
      <FormActions {...save} pending={save.isPending} connected={connected} label="Save customer" />
    </form>
  );
}

export function OpportunityForm({
  api,
  device,
  connected,
  done,
  customers,
  service,
}: Props & {
  customers: RevenueCustomer[];
  service: RevenueDashboard['service'];
}) {
  const [selected, select] = useState('');
  const [error, setError] = useState('');
  const customer = customers.find(item => item.id === selected);
  const save = useRevenueWrite(api.createRevenueOpportunity, done);
  return (
    <form
      onSubmit={event => {
        const data = formData(event);
        setError('');
        try {
          if (!customer) throw new Error('Choose the customer for this opportunity.');
          save.submit({
            requester_device_id: device,
            customer_id: customer.id,
            record_mode: customer.record_mode,
            title: value(data, 'title'),
            description: value(data, 'description'),
            source: value(data, 'source') as 'direct' | 'manual',
            source_ref: value(data, 'source_ref'),
            currency: 'INR',
            budget_minor: minorAmount(value(data, 'budget')),
            estimated_expenses_minor: minorAmount(value(data, 'expenses')),
            expense_budget_minor: minorAmount(value(data, 'expense_budget')),
            estimated_minutes: count(data, 'minutes', 1),
            deadline_at: localDeadline(value(data, 'deadline')),
            language: 'python',
            dependencies: lines(value(data, 'dependencies')),
            file_count: count(data, 'files', 1),
            total_bytes: count(data, 'bytes', 1),
            expected_test_count: count(data, 'tests', 1),
            rights_confirmed: confirmed(data, 'rights'),
            confidentiality_confirmed: confirmed(data, 'confidentiality'),
          });
        } catch (failure) {
          setError((failure as Error).message);
        }
      }}
    >
      <fieldset disabled={save.isPending || save.uncertain} className="space-y-4">
        <label className="block text-xs">
          Customer
          <select
            name="customer_id"
            className={`${field} mt-2`}
            required
            value={selected}
            onChange={event => select(event.target.value)}
          >
            <option value="">Choose a saved customer</option>
            {customers.map(item => (
              <option key={item.id} value={item.id}>
                {item.name} · {item.record_mode === 'test' ? 'Test' : 'Live'}
              </option>
            ))}
          </select>
        </label>
        {customer && (
          <p className={muted}>
            {customer.record_mode === 'test'
              ? 'This opportunity is a test record and cannot contribute to actual income.'
              : 'This is a live customer opportunity. Forecasts remain separate from confirmed income.'}
          </p>
        )}
        <Field label="Opportunity title" name="title" />
        <TextField label="Reported issue and requested outcome" name="description" rows={4} />
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block text-xs">
            Request source
            <select name="source" className={`${field} mt-2`} defaultValue="direct">
              <option value="direct">Direct customer request</option>
              <option value="manual">Manual entry</option>
            </select>
          </label>
          <Field
            label="Unique source reference"
            name="source_ref"
            hint="An existing request, email, or marketplace reference. Used to prevent duplicates."
          />
          <Field label="Customer budget (INR)" name="budget" />
          <Field label="Estimated expenses (INR)" name="expenses" value="0" />
          <Field label="Maximum expense budget (INR)" name="expense_budget" value="0" />
          <Field
            label="Estimated work (minutes)"
            name="minutes"
            type="number"
            min={1}
            max={10080}
            hint={`The supported service allows up to ${service.max_estimated_minutes ?? 120} estimated minutes; execution has its own shorter time limit.`}
          />
          <Field
            label="Delivery deadline (your local time)"
            name="deadline"
            type="datetime-local"
          />
          <Field
            label="Project file count"
            name="files"
            type="number"
            min={1}
            max={2000}
            hint={`Supported service maximum: ${service.max_files} files.`}
          />
          <Field
            label="Total source size (bytes)"
            name="bytes"
            type="number"
            min={1}
            max={16777216}
            hint={`Supported service maximum: ${service.max_total_bytes} bytes.`}
          />
          <Field label="Expected discovered tests" name="tests" type="number" min={1} />
        </div>
        <TextField
          label="Dependencies, one per line"
          name="dependencies"
          value="Python standard library"
          hint="Only the supported service is eligible. Other dependencies are assessed as unsupported."
        />
        <Check name="rights">
          I am authorized to use this customer source and request; it contains no employer or
          unrelated customer material.
        </Check>
        <Check name="confidentiality">
          The customer data is permitted in an isolated workspace, with unrelated projects and
          credentials excluded.
        </Check>
        <p className={muted}>
          The server assesses feasibility, risk, deadline and forecast profit. This form does not
          accept a job or contact its customer.
        </p>
      </fieldset>
      <FormActions
        {...save}
        pending={save.isPending}
        localError={error}
        connected={connected}
        label="Assess opportunity"
      />
    </form>
  );
}

function proposalPayload(
  data: FormData,
  attachments: RevenueAttachment[] = []
): RevenueProposalPayload {
  return {
    recipient: value(data, 'recipient'),
    job_reference: value(data, 'job_reference'),
    scope: value(data, 'scope'),
    deliverables: lines(value(data, 'deliverables')),
    amount_minor: minorAmount(value(data, 'amount')),
    currency: 'INR',
    deadline_at: localDeadline(value(data, 'deadline')),
    milestones: lines(value(data, 'milestones')).map(line => {
      const [name, amount, extra] = line.split('|').map(item => item.trim());
      if (!name || !amount || extra !== undefined)
        throw new Error('Use milestone name | INR amount on each line.');
      return { name, amount_minor: minorAmount(amount) };
    }),
    application_cost_minor: minorAmount(value(data, 'application_cost')),
    estimated_expenses_minor: minorAmount(value(data, 'expenses')),
    expense_budget_minor: minorAmount(value(data, 'expense_budget')),
    assumptions: lines(value(data, 'assumptions')),
    exclusions: lines(value(data, 'exclusions')),
    acceptance_criteria: lines(value(data, 'acceptance')),
    expected_test_count: count(data, 'tests', 1),
    attachments,
    outgoing_message: rawValue(data, 'outgoing_message'),
  };
}

type ProposalFormProps = Props & {
  opportunity: RevenueOpportunity;
  customer?: RevenueCustomer;
  current?: RevenueProposal;
};

export function ProposalForm(props: ProposalFormProps) {
  const { device, opportunity, current } = props;
  return (
    <ProposalFormContent
      key={`${device}:${opportunity.customer_id}:${opportunity.record_mode}:${opportunity.id}:${current?.id ?? 'new'}:${current?.revision ?? 0}:${current?.payload_digest ?? ''}`}
      {...props}
    />
  );
}

function ProposalFormContent({
  api,
  device,
  connected,
  done,
  opportunity,
  customer,
  current,
}: ProposalFormProps) {
  const [error, setError] = useState('');
  const [message, setMessage] = useState(current?.outgoing_message ?? '');
  const form = useRef<HTMLFormElement>(null);
  const attachments = useProposalAttachments(
    {
      api,
      device,
      connected,
      customerId: opportunity.customer_id,
      mode: opportunity.record_mode,
    },
    current?.attachments ?? []
  );
  const save = useRevenueWrite(
    (body: Parameters<WorkspaceApi['createRevenueProposal']>[0]) =>
      current
        ? api.reviseRevenueProposal(current.id, {
            requester_device_id: body.requester_device_id,
            idempotency_key: body.idempotency_key,
            expected_revision: current.revision,
            expected_payload_digest: current.payload_digest,
            proposal: revenueProposalPayloadSchema.parse(body),
          })
        : api.createRevenueProposal(body),
    done
  );
  function compose() {
    if (!form.current) return;
    try {
      const payload = proposalPayload(new FormData(form.current), attachments.checkedSelection());
      setMessage(
        [
          `Hello ${payload.recipient},`,
          `Proposal for ${payload.job_reference || opportunity.title}.`,
          `Proposed scope:\n${payload.scope}`,
          `Deliverables:\n${payload.deliverables.map(item => `- ${item}`).join('\n')}`,
          `Price: ${money(payload.amount_minor, 'INR')}. Delivery deadline: ${new Date(payload.deadline_at).toLocaleString()}.`,
          `Acceptance criteria:\n${payload.acceptance_criteria.map(item => `- ${item}`).join('\n')}`,
          payload.milestones.length
            ? `Milestones:\n${payload.milestones.map(item => `- ${item.name}: ${money(item.amount_minor, 'INR')}`).join('\n')}`
            : '',
          payload.assumptions.length ? `Assumptions:\n${payload.assumptions.join('\n')}` : '',
          payload.exclusions.length ? `Exclusions:\n${payload.exclusions.join('\n')}` : '',
          payload.attachments.length
            ? `Attachments:\n${payload.attachments.map(item => `${item.filename} · SHA-256 ${item.sha256}`).join('\n')}`
            : '',
        ]
          .filter(Boolean)
          .join('\n\n')
      );
      setError('');
    } catch (failure) {
      setError((failure as Error).message);
    }
  }
  return (
    <form
      ref={form}
      onSubmit={event => {
        const data = formData(event);
        setError('');
        try {
          if (!connected) throw new Error('Connect the current paired device before saving.');
          if (
            current &&
            (current.customer_id !== opportunity.customer_id ||
              current.record_mode !== opportunity.record_mode ||
              current.opportunity_id !== opportunity.id)
          )
            throw new Error(
              'The proposal no longer matches this customer and opportunity. Reopen its current record.'
            );
          save.submit({
            requester_device_id: device,
            opportunity_id: opportunity.id,
            ...proposalPayload(data, attachments.checkedSelection()),
          });
        } catch (failure) {
          setError((failure as Error).message);
        }
      }}
    >
      <fieldset disabled={save.isPending || save.uncertain} className="space-y-4">
        {current && (
          <Notice>
            Saving a changed revision invalidates its previous approval. Existing accepted jobs
            cannot be silently changed.
          </Notice>
        )}
        <p className={muted}>
          {opportunity.record_mode === 'test' ? 'Test proposal' : 'Live proposal'} ·{' '}
          {opportunity.title}
        </p>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field
            label="Exact recipient"
            name="recipient"
            value={current?.recipient ?? customer?.contact}
          />
          <Field
            label="Customer job reference"
            name="job_reference"
            value={current?.job_reference ?? opportunity.source_ref}
          />
        </div>
        <TextField
          label="Exact work scope"
          name="scope"
          value={current?.scope ?? opportunity.description}
          rows={4}
        />
        <TextField
          label="Deliverables, one per line"
          name="deliverables"
          value={current?.deliverables.join('\n')}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <Field
            label="Price (INR)"
            name="amount"
            value={((current?.amount_minor ?? opportunity.budget_minor) / 100).toFixed(2)}
          />
          <Field
            label="Delivery deadline (your local time)"
            name="deadline"
            type="datetime-local"
            value={dateInput(current?.deadline_at ?? opportunity.deadline_at)}
          />
          <Field
            label="Application cost (INR)"
            name="application_cost"
            value={((current?.application_cost_minor ?? 0) / 100).toFixed(2)}
          />
          <Field
            label="Estimated expenses (INR)"
            name="expenses"
            value={(
              (current?.estimated_expenses_minor ?? opportunity.estimated_expenses_minor) / 100
            ).toFixed(2)}
          />
          <Field
            label="Expense budget (INR)"
            name="expense_budget"
            value={(
              (current?.expense_budget_minor ?? opportunity.expense_budget_minor) / 100
            ).toFixed(2)}
          />
          <Field
            label="Expected discovered tests"
            name="tests"
            type="number"
            min={1}
            value={current?.expected_test_count ?? opportunity.expected_test_count}
          />
        </div>
        <TextField
          label="Milestones"
          name="milestones"
          value={current?.milestones
            .map(item => `${item.name} | ${(item.amount_minor / 100).toFixed(2)}`)
            .join('\n')}
          required={false}
          hint="One per line: milestone name | INR amount. Their total must match the quote."
        />
        <TextField
          label="Immutable acceptance criteria, one per line"
          name="acceptance"
          value={current?.acceptance_criteria.join('\n')}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <TextField
            label="Assumptions, one per line"
            name="assumptions"
            required={false}
            value={current?.assumptions.join('\n')}
          />
          <TextField
            label="Exclusions, one per line"
            name="exclusions"
            required={false}
            value={current?.exclusions.join('\n')}
          />
        </div>
        <ProposalAttachmentEditor state={attachments} disabled={save.isPending || save.uncertain} />
        <button type="button" className={outline} disabled={attachments.busy} onClick={compose}>
          Compose message from these terms
        </button>
        <label className="block text-xs">
          Complete outgoing message
          <textarea
            className={`${field} mt-2`}
            name="outgoing_message"
            value={message}
            onChange={event => setMessage(event.target.value)}
            rows={7}
            maxLength={4000}
            required
          />
        </label>
      </fieldset>
      <FormActions
        {...save}
        pending={save.isPending}
        localError={error}
        connected={connected && !attachments.busy}
        label={current ? 'Save new revision' : 'Save proposal draft'}
      />
    </form>
  );
}

export function PolicyForm({ api, device, connected, done }: Props) {
  const [error, setError] = useState('');
  const save = useRevenueWrite(api.reviewRevenuePolicy, done);
  return (
    <form
      onSubmit={event => {
        const data = formData(event);
        setError('');
        try {
          save.submit({
            requester_device_id: device,
            employment_review_confirmed: confirmed(data, 'employment'),
            contract_review_confirmed: confirmed(data, 'contract'),
            tax_review_confirmed: confirmed(data, 'tax'),
            marketplace_review_confirmed: confirmed(data, 'marketplace'),
            customer_data_authorized: confirmed(data, 'data'),
          });
        } catch (failure) {
          setError((failure as Error).message);
        }
      }}
    >
      <fieldset disabled={save.isPending || save.uncertain} className="space-y-4">
        <p className={muted}>
          Review these considerations before executing paid work. Each acknowledgment records your
          review; it does not determine your legal or employment obligations.
        </p>
        <Check name="employment">
          I reviewed my employment policy and any outside-work restrictions.
        </Check>
        <Check name="contract">
          I reviewed contractual and intellectual-property obligations for this independent work.
        </Check>
        <Check name="tax">I reviewed the applicable tax and record-keeping requirements.</Check>
        <Check name="marketplace">
          I reviewed the relevant marketplace terms, including AI-use and proposal requirements.
        </Check>
        <Check name="data">
          I have permission to process customer data, and will exclude employer material, unrelated
          repositories and credentials.
        </Check>
      </fieldset>
      <FormActions
        {...save}
        pending={save.isPending}
        localError={error}
        connected={connected}
        label="Record my review"
      />
    </form>
  );
}

export function AcceptedJobForm({
  api,
  device,
  connected,
  done,
  proposal,
}: Props & { proposal: RevenueProposal }) {
  const [error, setError] = useState('');
  const save = useRevenueWrite(api.createRevenueJob, done);
  return (
    <form
      onSubmit={event => {
        const data = formData(event);
        setError('');
        try {
          save.submit({
            requester_device_id: device,
            proposal_id: proposal.id,
            acceptance_evidence: {
              reference: value(data, 'reference'),
              sha256: sha(value(data, 'sha256')),
              owner_verified: confirmed(data, 'verified'),
              accepted_payload_digest: proposal.payload_digest,
            },
          });
        } catch (failure) {
          setError((failure as Error).message);
        }
      }}
    >
      <fieldset disabled={save.isPending || save.uncertain} className="space-y-4">
        <Notice>
          {proposal.record_mode === 'test'
            ? 'Use clearly labeled simulated customer acceptance for this test record.'
            : 'Record evidence that the customer already accepted this exact approved proposal. This does not accept an external contract.'}
        </Notice>
        <p className={muted}>
          Revision {proposal.revision} · {money(proposal.amount_minor, 'INR')} · exact payload{' '}
          <span className="break-all">{proposal.payload_digest}</span>
        </p>
        <Field label="Acceptance evidence reference" name="reference" />
        <Field label="Evidence SHA-256" name="sha256" />
        <Check name="verified">
          I verified this evidence and that it accepts the exact scope, price and deadline above.
        </Check>
      </fieldset>
      <FormActions
        {...save}
        pending={save.isPending}
        localError={error}
        connected={connected}
        label="Record accepted job"
      />
    </form>
  );
}

export function LedgerForm({ api, device, connected, done, jobs }: Props & { jobs: RevenueJob[] }) {
  const [selectedJob, selectJob] = useState('');
  const [kind, setKind] = useState<RevenueLedgerInput['kind']>('customer_payment');
  const [status, setStatus] = useState<'unverified' | 'confirmed'>('unverified');
  const [error, setError] = useState('');
  const selected = jobs.find(item => item.id === selectedJob);
  const requiresJob = ['agreed_value', 'customer_payment', 'refund'].includes(kind);
  const save = useRevenueWrite(api.createRevenueLedgerEntry, done);
  return (
    <form
      onSubmit={event => {
        const data = formData(event);
        setError('');
        try {
          if (requiresJob && !selected)
            throw new Error('Choose the exact job for this financial record.');
          const verified = status === 'confirmed' ? confirmed(data, 'verified') : false;
          save.submit({
            requester_device_id: device,
            job_id: selected?.id ?? null,
            record_mode: selected?.record_mode ?? (value(data, 'record_mode') as RevenueMode),
            kind,
            amount_minor: minorAmount(value(data, 'amount')),
            currency: 'INR',
            status,
            occurred_at: localDeadline(value(data, 'occurred_at')),
            evidence_reference: value(data, 'reference'),
            evidence_sha256: verified
              ? sha(value(data, 'sha256'))
              : value(data, 'sha256')
                ? sha(value(data, 'sha256'))
                : null,
            note: value(data, 'note'),
            owner_verified: verified,
          });
        } catch (failure) {
          setError((failure as Error).message);
        }
      }}
    >
      <fieldset disabled={save.isPending || save.uncertain} className="space-y-4">
        <Notice>
          This records a transaction or balance snapshot. It never initiates a payment or
          withdrawal.
        </Notice>
        <label className="block text-xs">
          Related job
          <select
            className={`${field} mt-2`}
            value={selectedJob}
            required={requiresJob}
            onChange={event => selectJob(event.target.value)}
          >
            <option value="">No related job</option>
            {jobs.map(item => (
              <option key={item.id} value={item.id}>
                {item.title} · {item.record_mode}
              </option>
            ))}
          </select>
        </label>
        {selected ? (
          <p className={muted}>Record mode is inherited from this {selected.record_mode} job.</p>
        ) : (
          <ModeField />
        )}
        <label className="block text-xs">
          Record type
          <select
            name="kind"
            className={`${field} mt-2`}
            value={kind}
            onChange={event => setKind(event.target.value as RevenueLedgerInput['kind'])}
          >
            {ledgerKind.options.map(kind => (
              <option key={kind} value={kind}>
                {humanState(kind)}
              </option>
            ))}
          </select>
        </label>
        <p className={muted}>
          Amounts are positive; the record type determines income or expense. Available funds is a
          balance snapshot. Bank credits, settlements and withdrawals are not counted again as
          income.
        </p>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Amount (INR)" name="amount" />
          <Field label="Occurred at (your local time)" name="occurred_at" type="datetime-local" />
        </div>
        <label className="block text-xs">
          Evidence status
          <select
            className={`${field} mt-2`}
            value={status}
            onChange={event => setStatus(event.target.value as typeof status)}
          >
            <option value="unverified">Unverified — excluded from actual totals</option>
            <option value="confirmed">Owner-verified source evidence</option>
          </select>
        </label>
        <Field
          label="Source evidence reference"
          name="reference"
          required={status === 'confirmed'}
        />
        <Field label="Source evidence SHA-256" name="sha256" required={status === 'confirmed'} />
        <TextField label="Record note" name="note" required={false} />
        {status === 'confirmed' && (
          <Check name="verified">
            I checked this amount against the source evidence. This is my verified record, not an
            independently fetched provider or bank balance.
          </Check>
        )}
      </fieldset>
      <FormActions
        {...save}
        pending={save.isPending}
        localError={error}
        connected={connected}
        label="Save financial record"
      />
    </form>
  );
}

export function ReceiptForm({
  api,
  device,
  connected,
  done,
  kind,
  entity,
}: Props & { kind: RevenueEntityKind; entity: RevenueReviewEntity }) {
  const [error, setError] = useState('');
  const save = useRevenueWrite(
    (body: Parameters<WorkspaceApi['recordRevenueReceipt']>[2]) =>
      api.recordRevenueReceipt(kind, entity.id, body),
    done
  );
  return (
    <form
      onSubmit={event => {
        const data = formData(event);
        setError('');
        try {
          save.submit({
            requester_device_id: device,
            expected_payload_digest: entity.payload_digest,
            outcome: value(data, 'outcome') as 'confirmed' | 'unknown' | 'confirmed_not_sent',
            provider: value(data, 'provider'),
            reference: value(data, 'reference'),
            evidence_sha256: sha(value(data, 'sha256')),
            owner_verified: confirmed(data, 'verified'),
          });
        } catch (failure) {
          setError((failure as Error).message);
        }
      }}
    >
      <fieldset disabled={save.isPending || save.uncertain} className="space-y-4">
        <Notice>
          Record the provider state you checked manually. An unknown result remains unresolved; no
          submission is retried automatically.
        </Notice>
        <label className="block text-xs">
          Observed submission outcome
          <select name="outcome" className={`${field} mt-2`} defaultValue="unknown">
            <option value="unknown">Unknown — reconcile before any retry</option>
            <option value="confirmed">Submission confirmed by evidence</option>
            <option value="confirmed_not_sent">Confirmed not sent</option>
          </select>
        </label>
        <Field label="Provider or customer channel" name="provider" />
        <Field label="Receipt evidence reference" name="reference" />
        <Field label="Receipt evidence SHA-256" name="sha256" />
        <Check name="verified">
          I checked the source evidence and its relation to this exact revision and outgoing
          message.
        </Check>
      </fieldset>
      <FormActions
        {...save}
        pending={save.isPending}
        localError={error}
        connected={connected}
        label="Record submission evidence"
      />
    </form>
  );
}

export function DeliveryForm({
  api,
  device,
  connected,
  done,
  job,
  recipient,
}: Props & { job: RevenueJob; recipient?: string }) {
  const save = useRevenueWrite(
    (body: Parameters<WorkspaceApi['prepareRevenueDelivery']>[1]) =>
      api.prepareRevenueDelivery(job.id, body),
    done
  );
  return (
    <form
      onSubmit={event => {
        const data = formData(event);
        save.submit({
          requester_device_id: device,
          recipient: value(data, 'recipient'),
          outgoing_message: rawValue(data, 'message'),
          limitations: lines(value(data, 'limitations')),
        });
      }}
    >
      <fieldset disabled={save.isPending || save.uncertain} className="space-y-4">
        <Notice>
          The server must find independent verification of the exact candidate and artifact hashes
          before it can prepare this delivery.
        </Notice>
        {job.blockers.length > 0 && <TextList items={job.blockers} />}
        <Field label="Exact delivery recipient" name="recipient" value={recipient} />
        <TextField label="Complete delivery message" name="message" rows={7} />
        <TextField label="Known limitations, one per line" name="limitations" required={false} />
        <p className={muted}>
          Source revisions, artifact hashes and verification results come from the execution
          pipeline. This form cannot supply or replace them.
        </p>
      </fieldset>
      <FormActions
        {...save}
        pending={save.isPending}
        connected={connected}
        label="Prepare delivery for review"
      />
    </form>
  );
}
