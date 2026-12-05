import { z } from 'zod';
import type { JsonRequest } from './client';
import { WebApiError } from './errors';

const id = z.string().regex(/^[0-9a-f]{32}$/);
const digest = z.string().regex(/^[0-9a-f]{64}$/);
const date = z.iso.datetime({ offset: true });
const text = z.string().max(16000);
const short = z.string().max(1000);
const nonnegative = z.number().int().nonnegative().safe();
const integer = z.number().int().safe();
const currency = z.literal('INR');
export const revenueMode = z.enum(['live', 'test']);
const strings = z.array(text).max(100);
const common = { id, record_mode: revenueMode, created_at: date, updated_at: date };
export const attachment = z.object({
  filename: z.string().min(1).max(240),
  sha256: digest,
  artifact_id: z.string().min(1).max(128).nullish(),
});
const attachments = z.array(attachment).max(20);
const customerFields = {
  name: z.string().min(1).max(240),
  contact: short,
  source: z.enum(['direct', 'manual']),
};
const customer = z.object({ ...common, ...customerFields });
const opportunityFields = {
  customer_id: id,
  title: z.string().min(1).max(300),
  description: text,
  source: z.enum(['direct', 'manual']),
  source_ref: short,
  currency,
  budget_minor: nonnegative,
  estimated_expenses_minor: nonnegative,
  expense_budget_minor: nonnegative,
  estimated_minutes: nonnegative,
  deadline_at: date,
  language: short,
  dependencies: strings,
  file_count: nonnegative,
  total_bytes: nonnegative,
  expected_test_count: z.number().int().positive(),
  rights_confirmed: z.boolean(),
  confidentiality_confirmed: z.boolean(),
};
const opportunity = z.object({
  ...common,
  ...opportunityFields,
  status: short,
  assessment: z.object({
    eligible: z.boolean(),
    score: z.number().finite(),
    reasons: strings,
    forecast_profit_minor: integer,
  }),
});
const proposalFields = {
  recipient: z.string().min(1).max(1000),
  job_reference: short,
  scope: text,
  deliverables: strings,
  amount_minor: nonnegative,
  currency,
  deadline_at: date,
  milestones: z.array(z.object({ name: short, amount_minor: nonnegative })).max(20),
  application_cost_minor: nonnegative,
  estimated_expenses_minor: nonnegative,
  expense_budget_minor: nonnegative,
  assumptions: strings,
  exclusions: strings,
  acceptance_criteria: strings,
  expected_test_count: z.number().int().positive(),
  attachments,
  outgoing_message: text,
};
export const revenueProposalPayloadSchema = z.object(proposalFields);
const proposal = z.object({
  ...common,
  ...proposalFields,
  opportunity_id: id,
  customer_id: id,
  revision: z.number().int().positive(),
  status: short,
  payload_digest: digest,
  approval_id: id.nullable(),
  task_id: id.nullable(),
});
const acceptanceEvidence = z.object({
  reference: short,
  sha256: digest,
  owner_verified: z.literal(true),
  accepted_payload_digest: digest,
});
const job = z.object({
  ...common,
  proposal_id: id,
  customer_id: id,
  title: short,
  amount_minor: nonnegative,
  currency,
  deadline_at: date,
  status: short,
  task_id: id.nullable(),
  task_idempotency_key: z.string().nullable(),
  input_revision: z.string().nullable(),
  candidate_digest: digest.nullable(),
  attempts: nonnegative,
  max_attempts: nonnegative,
  blockers: strings,
  acceptance_evidence: acceptanceEvidence,
});
const deliveryFields = {
  recipient: z.string().min(1).max(1000),
  scope: text,
  outgoing_message: text,
  limitations: strings,
  attachments,
  candidate_digest: digest,
  input_revision: z.string(),
  verification: z.record(z.string(), z.unknown()),
};
const delivery = z.object({
  ...common,
  ...deliveryFields,
  job_id: id,
  customer_id: id,
  revision: z.number().int().positive(),
  status: short,
  payload_digest: digest,
  approval_id: id.nullable(),
  task_id: id.nullable(),
  execution_task_id: id,
});
const approvalRef = z.object({
  id,
  task_id: id,
  operation_digest: digest,
  kind: z.enum(['proposal', 'delivery']),
  entity_id: id,
  revision: z.number().int().positive(),
  status: short,
  expires_at: date,
  record_mode: revenueMode,
});
export const ledgerKind = z.enum([
  'agreed_value',
  'customer_payment',
  'platform_fee',
  'refund',
  'infrastructure_expense',
  'proposal_expense',
  'available_funds',
  'withdrawal',
  'settlement',
  'bank_credit',
]);
const ledgerFields = {
  job_id: id.nullable(),
  kind: ledgerKind,
  amount_minor: nonnegative,
  currency,
  status: z.enum(['unverified', 'confirmed']),
  occurred_at: date,
  evidence_reference: short,
  evidence_sha256: digest.nullable(),
  note: text,
  record_mode: revenueMode,
};
const ledger = z.object({
  ...common,
  ...ledgerFields,
  revision: z.number().int().positive(),
  payload_digest: digest,
});
const policy = z.object({
  commercial_review_required: z.boolean(),
  external_submission_enabled: z.literal(false),
  withdrawals_enabled: z.literal(false),
  employment_review_confirmed: z.boolean(),
});
const healthItem = z.object({ status: short, message: text });
const upworkSearch = z.object({
  provider: z.literal('upwork_graphql'),
  source_attribution: z.literal('Upwork official GraphQL API'),
  source_endpoint: z.literal('https://api.upwork.com/graphql'),
  retrieved_at: date,
  search_expression: z.string().min(1).max(512),
  sort_order: z.literal('RECENCY'),
  max_results: z.literal(5),
  persisted: z.literal(false),
  ranked: z.literal(false),
  items: z
    .array(
      z.object({
        id: z.string().min(1).max(128),
        title: z.string().min(1).max(500),
        description: z.string().max(20000).nullable(),
        ciphertext: z.string().max(128).nullable(),
        amount: z
          .object({
            displayValue: z.string().max(80),
            currency: z.string().max(3),
          })
          .nullable(),
      })
    )
    .max(5),
});
const dashboard = z.object({
  schema_version: z.literal(1),
  requester_device_id: id,
  generated_at: date,
  service: z.object({
    id: short,
    name: short,
    currency,
    weekly_target_minor: nonnegative,
    minimum_profit_minor: nonnegative,
    max_files: nonnegative,
    max_file_bytes: nonnegative,
    max_total_bytes: nonnegative,
    max_duration_seconds: nonnegative,
    max_repair_attempts: nonnegative,
    max_estimated_minutes: nonnegative.optional(),
    test_command: short,
    dependencies: strings,
    limitations: strings,
  }),
  policy,
  metrics: z.object({
    currency,
    weekly_target_minor: nonnegative,
    weekly_revenue_minor: integer,
    weekly_expenses_minor: integer,
    weekly_profit_minor: integer,
    monthly_revenue_minor: integer,
    monthly_expenses_minor: integer,
    monthly_profit_minor: integer,
    forecast_profit_minor: integer,
    pending_payment_minor: integer,
    confirmed_bank_credits_minor: integer,
    available_funds_minor: integer.nullable(),
    test_record_count: nonnegative,
  }),
  health: z.object({
    scheduler: healthItem,
    worker: healthItem,
    execution: healthItem,
    marketplace: healthItem,
  }),
  customers: z.array(customer).max(1000),
  opportunities: z.array(opportunity).max(1000),
  proposals: z.array(proposal).max(1000),
  jobs: z.array(job).max(1000),
  deliverables: z.array(delivery).max(1000),
  approvals: z.array(approvalRef).max(1000),
  ledger: z.array(ledger).max(2000),
  activity: z
    .array(
      z.object({
        id: z.number().int().positive(),
        entity_type: short,
        entity_id: id,
        event: short,
        created_at: date,
        record_mode: revenueMode,
        summary: text,
      })
    )
    .max(2000),
  deadlines: z
    .array(
      z.object({
        job_id: id,
        title: short,
        deadline_at: date,
        overdue: z.boolean(),
        record_mode: revenueMode,
      })
    )
    .max(1000),
  workspace_presets: z
    .array(
      z.object({
        id: z.string().min(1).max(100),
        name: short,
        customer_id: id,
        record_mode: revenueMode,
      })
    )
    .max(100),
  truncated: z.boolean(),
});

export type RevenueMode = z.infer<typeof revenueMode>;
export type RevenueDashboard = z.infer<typeof dashboard>;
export type RevenueCustomer = z.infer<typeof customer>;
export type RevenueOpportunity = z.infer<typeof opportunity>;
export type RevenueProposal = z.infer<typeof proposal>;
export type RevenueJob = z.infer<typeof job>;
export type RevenueDelivery = z.infer<typeof delivery>;
export type RevenueAttachment = z.infer<typeof attachment>;
export type RevenueProposalPayload = z.infer<typeof revenueProposalPayloadSchema>;
export type RevenuePolicy = z.infer<typeof policy>;
export type RevenueLedgerEntry = z.infer<typeof ledger>;
export type RevenueEntityKind = 'proposals' | 'deliveries';
export type RevenueReviewEntity = RevenueProposal | RevenueDelivery;
export type RevenueWrite = { requester_device_id: string; idempotency_key: string };
export type RevenueUpworkSearch = z.infer<typeof upworkSearch>;
export type RevenueCustomerInput = RevenueWrite &
  z.infer<z.ZodObject<typeof customerFields>> & { record_mode: RevenueMode };
export type RevenueOpportunityInput = RevenueWrite &
  z.infer<z.ZodObject<typeof opportunityFields>> & { record_mode: RevenueMode };
export type RevenueProposalInput = RevenueWrite &
  RevenueProposalPayload & { opportunity_id: string };
export type RevenueRevision = RevenueWrite & {
  expected_revision: number;
  expected_payload_digest: string;
};
export type RevenueLedgerInput = RevenueWrite &
  z.infer<z.ZodObject<typeof ledgerFields>> & { owner_verified: boolean };
export type RevenuePolicyInput = RevenueWrite & {
  employment_review_confirmed: boolean;
  contract_review_confirmed: boolean;
  tax_review_confirmed: boolean;
  marketplace_review_confirmed: boolean;
  customer_data_authorized: boolean;
};
export type RevenueReceiptInput = RevenueWrite & {
  expected_payload_digest: string;
  outcome: 'confirmed' | 'unknown' | 'confirmed_not_sent';
  provider: string;
  reference: string;
  evidence_sha256: string;
  owner_verified: true;
};

function sameId<T extends { id: string }>(result: T, expected: string): T {
  if (result.id !== expected) throw new WebApiError('protocol');
  return result;
}

export function createRevenueApi(request: JsonRequest, csrf: string) {
  const base = '/v1/web/revenue';
  const scoped = (path: string, device: string) =>
    `${base}${path}?requester_device_id=${encodeURIComponent(id.parse(device))}`;
  const entityPath = (kind: string, entity: string) =>
    `${base}/${kind}/${encodeURIComponent(id.parse(entity))}`;
  const write = (body: RevenueWrite) => ({ method: 'POST' as const, csrf, body });
  const statuses = [200, 201, 202] as const;
  return {
    revenueDashboard: (device: string, signal?: AbortSignal) =>
      request(scoped('/dashboard', device), 200, dashboard, { signal }).then(data => {
        if (data.requester_device_id !== device) throw new WebApiError('protocol');
        return data;
      }),
    searchRevenueUpwork: (
      body: RevenueWrite & { search_expression: string; owner_directed: true },
      signal?: AbortSignal
    ) =>
      request(`${base}/providers/upwork/search`, 200, upworkSearch, {
        ...write(body),
        signal,
        timeoutMs: 25_000,
      }).then(result => {
        if (result.search_expression !== body.search_expression) throw new WebApiError('protocol');
        return result;
      }),
    revenueCustomer: (entity: string, device: string, signal?: AbortSignal) =>
      request(scoped(`/customers/${encodeURIComponent(id.parse(entity))}`, device), 200, customer, {
        signal,
      }).then(result => sameId(result, entity)),
    revenueOpportunity: (entity: string, device: string, signal?: AbortSignal) =>
      request(
        scoped(`/opportunities/${encodeURIComponent(id.parse(entity))}`, device),
        200,
        opportunity,
        { signal }
      ).then(result => sameId(result, entity)),
    revenueProposal: (entity: string, device: string, signal?: AbortSignal) =>
      request(scoped(`/proposals/${encodeURIComponent(id.parse(entity))}`, device), 200, proposal, {
        signal,
      }).then(result => sameId(result, entity)),
    revenueDelivery: (entity: string, device: string, signal?: AbortSignal) =>
      request(
        scoped(`/deliveries/${encodeURIComponent(id.parse(entity))}`, device),
        200,
        delivery,
        { signal }
      ).then(result => sameId(result, entity)),
    revenueJob: (entity: string, device: string, signal?: AbortSignal) =>
      request(scoped(`/jobs/${encodeURIComponent(id.parse(entity))}`, device), 200, job, {
        signal,
      }).then(result => sameId(result, entity)),
    revenueLedgerEntry: (entity: string, device: string, signal?: AbortSignal) =>
      request(scoped(`/ledger/${encodeURIComponent(id.parse(entity))}`, device), 200, ledger, {
        signal,
      }).then(result => sameId(result, entity)),
    createRevenueCustomer: (body: RevenueCustomerInput) =>
      request(`${base}/customers`, statuses, customer, write(body)),
    createRevenueOpportunity: (body: RevenueOpportunityInput) =>
      request(`${base}/opportunities`, statuses, opportunity, write(body)),
    createRevenueProposal: (body: RevenueProposalInput) =>
      request(`${base}/proposals`, statuses, proposal, write(body)),
    reviseRevenueProposal: (
      entity: string,
      body: RevenueRevision & { proposal: RevenueProposalPayload }
    ) =>
      request(`${entityPath('proposals', entity)}/revise`, statuses, proposal, write(body)).then(
        result => sameId(result, entity)
      ),
    requestRevenueApproval: (kind: RevenueEntityKind, entity: string, body: RevenueRevision) =>
      request(
        `${entityPath(kind, entity)}/request-approval`,
        statuses,
        z.object({ entity: z.union([proposal, delivery]), approval: approvalRef }),
        write(body)
      ).then(result => {
        sameId(result.entity, entity);
        if (
          result.approval.entity_id !== entity ||
          result.approval.kind !== (kind === 'proposals' ? 'proposal' : 'delivery')
        )
          throw new WebApiError('protocol');
        return result;
      }),
    requestRevenueChanges: (
      kind: RevenueEntityKind,
      entity: string,
      body: RevenueRevision & { reason: string }
    ) =>
      request(
        `${entityPath(kind, entity)}/request-changes`,
        statuses,
        z.union([proposal, delivery]),
        write(body)
      ).then(result => sameId(result, entity)),
    createRevenueJob: (
      body: RevenueWrite & {
        proposal_id: string;
        acceptance_evidence: z.infer<typeof acceptanceEvidence>;
      }
    ) => request(`${base}/jobs`, statuses, job, write(body)),
    startRevenueJob: (
      entity: string,
      body: RevenueWrite & { workspace_preset_id: string; expected_proposal_digest: string }
    ) =>
      request(`${entityPath('jobs', entity)}/start`, statuses, job, write(body)).then(result =>
        sameId(result, entity)
      ),
    cancelRevenueJob: (entity: string, body: RevenueWrite) =>
      request(`${entityPath('jobs', entity)}/cancel`, statuses, job, write(body)).then(result =>
        sameId(result, entity)
      ),
    prepareRevenueDelivery: (
      entity: string,
      body: RevenueWrite & { recipient: string; outgoing_message: string; limitations: string[] }
    ) =>
      request(
        `${entityPath('jobs', entity)}/prepare-delivery`,
        statuses,
        delivery,
        write(body)
      ).then(result => {
        if (result.job_id !== entity) throw new WebApiError('protocol');
        return result;
      }),
    recordRevenueReceipt: (kind: RevenueEntityKind, entity: string, body: RevenueReceiptInput) =>
      request(
        `${entityPath(kind, entity)}/receipt`,
        statuses,
        z.union([proposal, delivery]),
        write(body)
      ).then(result => sameId(result, entity)),
    createRevenueLedgerEntry: (body: RevenueLedgerInput) =>
      request(`${base}/ledger`, statuses, ledger, write(body)),
    confirmRevenueLedgerEntry: (
      entity: string,
      body: RevenueRevision & {
        evidence_reference: string;
        evidence_sha256: string;
        owner_verified: true;
      }
    ) =>
      request(`${entityPath('ledger', entity)}/confirm`, statuses, ledger, write(body)).then(
        result => sameId(result, entity)
      ),
    reviewRevenuePolicy: (body: RevenuePolicyInput) =>
      request(`${base}/policy/review`, statuses, z.object({ policy }), write(body)),
  };
}
