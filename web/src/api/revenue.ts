import { z } from 'zod';
import type { Exchange, JsonRequest } from './client';
import { WebApiError } from './errors';
import { matchesSha256 } from './integrity';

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
  artifact_id: digest.nullish(),
});
const attachments = z.array(attachment).max(20);
export const revenueRetentionPolicySchema = z.object({
  version: z.literal(1),
  customer_id: id,
  record_mode: revenueMode,
  revision: nonnegative,
  source_retention_days: z.number().int().min(1).max(7),
  artifact_retention_days: z.literal(7),
  source_retention_scope: z.literal('registered_execution_file_copies'),
  retained_records: z.tuple([
    z.literal('commercial_review_text'),
    z.literal('bounded_task_results_and_audit_text'),
    z.literal('source_hashes_and_filenames'),
  ]),
  provider_retention: z.literal('outside_local_cleanup'),
  policy_digest: digest,
});
const jobRetention = z
  .object({
    state: z.enum(['legacy_policy_review_required', 'active', 'cleanup_pending', 'cleaned']),
    job_id: id,
    customer_id: id,
    record_mode: revenueMode,
    policy: revenueRetentionPolicySchema.nullable(),
    policy_digest: digest.nullable(),
    source_started_at: date.nullable().optional(),
    source_expires_at: date.nullable().optional(),
    expired: z.boolean().optional(),
    execution_allowed: z.boolean(),
    cleanup_complete: z.boolean(),
    blockers: strings,
    receipts: z.record(z.string(), z.unknown()).optional(),
    scope: short.optional(),
    preserved: strings.optional(),
    independent_retention: strings.optional(),
    erasure_claim: short.optional(),
  })
  .refine(value =>
    value.policy === null
      ? value.state === 'legacy_policy_review_required' &&
        value.policy_digest === null &&
        !value.execution_allowed &&
        !value.cleanup_complete
      : value.policy_digest === value.policy.policy_digest &&
        value.customer_id === value.policy.customer_id &&
        value.record_mode === value.policy.record_mode &&
        typeof value.expired === 'boolean' &&
        value.state !== 'legacy_policy_review_required' &&
        (!value.execution_allowed || (value.state === 'active' && !value.expired)) &&
        value.cleanup_complete === (value.state === 'cleaned')
  );
export const revenueResearchRepository = z
  .string()
  .regex(/^https:\/\/github\.com\/[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9_.-]{1,100}$/)
  .refine(value => !['.', '..'].includes(value.slice(value.lastIndexOf('/') + 1)));
const researchStatus = z.discriminatedUnion('requested', [
  z.object({ requested: z.literal(false), required_before_execution: z.literal(false) }),
  z.object({
    requested: z.literal(true),
    required_before_execution: z.literal(true),
    id,
    job_id: id,
    task_id: id.nullable(),
    state: short,
    record_mode: revenueMode,
    proposal_digest: digest,
    question: z.string().min(1).max(500),
    repositories: z.array(revenueResearchRepository).min(1).max(5),
    expires_at: date,
    reads: nonnegative,
    max_reads: z.literal(30),
    max_reads_per_task: z.literal(12),
    packet_digest: digest.nullable(),
    sealed_at: date.nullable(),
    customer_source_shared: z.literal(false),
    project_tests_executed: z.literal(false),
    task_state: short.nullable().optional(),
    children: z
      .array(
        z.object({
          task_id: id,
          parent_task_id: id,
          task_state: short,
          agent_identity: short,
          progress_summary: short,
        })
      )
      .max(10)
      .optional(),
    packet: z.record(z.string(), z.unknown()).optional(),
  }),
]);
export const revenueAttachmentLimits = {
  bytes: 32768,
  customerFiles: 20,
  proposalFiles: 10,
  retentionHours: 168,
} as const;
const importedFilename = z
  .string()
  .min(1)
  .max(160)
  .regex(/^[A-Za-z0-9][A-Za-z0-9_. -]*\.(?:txt|md|pdf)$/i);
const importedAttachment = z
  .object({
    artifact_id: digest,
    customer_id: id,
    record_mode: revenueMode,
    filename: importedFilename,
    sha256: digest,
    size_bytes: z.number().int().positive().max(revenueAttachmentLimits.bytes),
    status: short,
    created_at: date,
    expires_at: date,
  })
  .refine(item => Date.parse(item.expires_at) > Date.parse(item.created_at));
const attachmentImport = z.object({
  requester_device_id: id,
  idempotency_key: z.string().regex(/^[A-Za-z0-9_-]{16,128}$/),
  customer_id: id,
  record_mode: revenueMode,
  filename: importedFilename,
  sha256: digest,
  content_base64: z.string().min(4).max(43692),
  retention_hours: z.number().int().min(1).max(revenueAttachmentLimits.retentionHours),
});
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
  source_retention_policy: revenueRetentionPolicySchema.nullish(),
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
  artifact_expires_at: date,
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
export type RevenueImportedAttachment = z.infer<typeof importedAttachment>;
export type RevenueAttachmentImport = z.infer<typeof attachmentImport>;
export type RevenueRetentionPolicy = z.infer<typeof revenueRetentionPolicySchema>;
export type RevenueJobRetention = z.infer<typeof jobRetention>;
export type RevenueResearchStatus = z.infer<typeof researchStatus>;
export type RevenueProposalPayload = z.infer<typeof revenueProposalPayloadSchema>;
export type RevenuePolicy = z.infer<typeof policy>;
export type RevenueLedgerEntry = z.infer<typeof ledger>;
export type RevenueEntityKind = 'proposals' | 'deliveries';
export type RevenueReviewEntity = RevenueProposal | RevenueDelivery;
export type RevenueWrite = { requester_device_id: string; idempotency_key: string };
export type RevenueRetentionUpdate = RevenueWrite & {
  source_retention_days: number;
  expected_revision: number;
  expected_policy_digest: string;
};
export type RevenueResearchRequest = RevenueWrite & {
  expected_proposal_digest: string;
  repositories: string[];
  question: string;
};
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

async function verifiedAttachment(
  response: Response,
  item: RevenueImportedAttachment,
  signal: AbortSignal
) {
  const length = response.headers.get('content-length');
  if (
    !response.body ||
    response.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !==
      'application/octet-stream' ||
    response.headers.get('content-disposition') !== `attachment; filename="${item.filename}"` ||
    response.headers.get('x-content-type-options')?.toLowerCase() !== 'nosniff' ||
    !response.headers
      .get('cache-control')
      ?.split(',')
      .some(value => value.trim() === 'no-store') ||
    (length !== null && Number(length) !== item.size_bytes)
  ) {
    await response.body?.cancel().catch(() => {});
    throw new WebApiError('integrity');
  }
  const bytes = new Uint8Array(item.size_bytes);
  const reader = response.body.getReader();
  let count = 0;
  try {
    for (;;) {
      signal.throwIfAborted();
      const chunk = await reader.read();
      signal.throwIfAborted();
      if (chunk.done) break;
      if (count + chunk.value.length > bytes.length) throw new WebApiError('integrity');
      bytes.set(chunk.value, count);
      count += chunk.value.length;
    }
  } catch (error) {
    if (signal.aborted) throw signal.reason;
    throw error instanceof WebApiError ? error : new WebApiError('connection');
  } finally {
    void reader.cancel().catch(() => {});
    reader.releaseLock();
  }
  if (count !== bytes.length || !(await matchesSha256(bytes, item.sha256)))
    throw new WebApiError('integrity');
  signal.throwIfAborted();
  if (Date.parse(item.expires_at) <= Date.now()) throw new WebApiError('integrity');
  return new Blob([bytes], { type: 'application/octet-stream' });
}

export function createRevenueApi(request: JsonRequest, exchange: Exchange, csrf: string) {
  const base = '/v1/web/revenue';
  const scoped = (path: string, device: string) =>
    `${base}${path}?requester_device_id=${encodeURIComponent(id.parse(device))}`;
  const entityPath = (kind: string, entity: string) =>
    `${base}/${kind}/${encodeURIComponent(id.parse(entity))}`;
  const write = (body: RevenueWrite) => ({ method: 'POST' as const, csrf, body });
  const statuses = [200, 201, 202] as const;
  return {
    revenueCustomerRetention: (
      entity: string,
      device: string,
      mode: RevenueMode,
      signal?: AbortSignal
    ) =>
      request(
        scoped(`/customers/${id.parse(entity)}/retention`, device),
        200,
        revenueRetentionPolicySchema,
        { signal }
      ).then(result => {
        if (result.customer_id !== entity || result.record_mode !== mode)
          throw new WebApiError('protocol');
        return result;
      }),
    updateRevenueCustomerRetention: (
      entity: string,
      mode: RevenueMode,
      body: RevenueRetentionUpdate
    ) =>
      request(
        `${entityPath('customers', entity)}/retention`,
        statuses,
        revenueRetentionPolicySchema,
        write(body)
      ).then(result => {
        if (
          result.customer_id !== entity ||
          result.record_mode !== mode ||
          result.revision !== body.expected_revision + 1 ||
          result.source_retention_days !== body.source_retention_days
        )
          throw new WebApiError('protocol');
        return result;
      }),
    revenueJobRetention: (entity: string, device: string, signal?: AbortSignal) =>
      request(scoped(`/jobs/${id.parse(entity)}/retention`, device), 200, jobRetention, {
        signal,
      }).then(result => {
        if (result.job_id !== entity) throw new WebApiError('protocol');
        return result;
      }),
    cleanupRevenueJobSource: (
      entity: string,
      body: RevenueWrite & { expected_policy_digest: string }
    ) =>
      request(
        `${entityPath('jobs', entity)}/cleanup-source`,
        statuses,
        jobRetention,
        write(body)
      ).then(result => {
        if (result.job_id !== entity || result.policy_digest !== body.expected_policy_digest)
          throw new WebApiError('protocol');
        return result;
      }),
    revenueJobResearch: (entity: string, device: string, signal?: AbortSignal) =>
      request(scoped(`/jobs/${id.parse(entity)}/research`, device), 200, researchStatus, {
        signal,
      }).then(result => {
        if (
          result.requested &&
          (result.job_id !== entity ||
            result.children?.some(child => child.parent_task_id !== result.task_id))
        )
          throw new WebApiError('protocol');
        return result;
      }),
    requestRevenueJobResearch: (entity: string, mode: RevenueMode, body: RevenueResearchRequest) =>
      request(`${entityPath('jobs', entity)}/research`, statuses, researchStatus, write(body)).then(
        result => {
          if (
            !result.requested ||
            result.job_id !== entity ||
            result.record_mode !== mode ||
            result.proposal_digest !== body.expected_proposal_digest ||
            result.question !== body.question.trim() ||
            JSON.stringify(result.repositories) !== JSON.stringify([...body.repositories].sort())
          )
            throw new WebApiError('protocol');
          return result;
        }
      ),
    revenueCustomerAttachments: (
      customerId: string,
      device: string,
      mode: RevenueMode,
      signal?: AbortSignal
    ) =>
      request(
        scoped(`/customers/${encodeURIComponent(id.parse(customerId))}/attachments`, device),
        200,
        z.object({
          attachments: z.array(importedAttachment).max(revenueAttachmentLimits.customerFiles),
        }),
        { signal }
      ).then(result => {
        if (
          result.attachments.some(
            item => item.customer_id !== customerId || item.record_mode !== mode
          ) ||
          new Set(result.attachments.map(item => item.artifact_id)).size !==
            result.attachments.length
        )
          throw new WebApiError('protocol');
        return result;
      }),
    importRevenueAttachment: (body: RevenueAttachmentImport, signal?: AbortSignal) => {
      const captured = attachmentImport.parse(body);
      let size: number;
      try {
        const decoded = atob(captured.content_base64);
        size = decoded.length;
        if (
          size < 1 ||
          size > revenueAttachmentLimits.bytes ||
          btoa(decoded) !== captured.content_base64
        )
          throw new Error('invalid attachment size or encoding');
      } catch {
        return Promise.reject(new WebApiError('protocol'));
      }
      return request(`${base}/attachments`, statuses, importedAttachment, {
        ...write(captured),
        signal,
      }).then(result => {
        if (
          result.customer_id !== captured.customer_id ||
          result.record_mode !== captured.record_mode ||
          result.filename !== captured.filename ||
          result.sha256 !== captured.sha256 ||
          result.size_bytes !== size ||
          result.status !== 'available'
        )
          throw new WebApiError('protocol');
        return result;
      });
    },
    downloadRevenueAttachment: (
      item: RevenueImportedAttachment,
      device: string,
      signal?: AbortSignal
    ) => {
      const captured = importedAttachment.parse(item);
      if (captured.status !== 'available' || Date.parse(captured.expires_at) <= Date.now())
        return Promise.reject(new WebApiError('integrity'));
      return exchange(
        scoped(`/attachments/${captured.artifact_id}/download`, device),
        200,
        { signal, accept: 'application/octet-stream' },
        (response, downloadSignal) => verifiedAttachment(response, captured, downloadSignal)
      );
    },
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
