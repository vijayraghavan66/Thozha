import { z } from 'zod';
import { matchesSha256 } from '../api/integrity';

const id = z.string().regex(/^[0-9a-f]{32}$/);
const digest = z.string().regex(/^[0-9a-f]{64}$/);
export const revenueDetailsSchema = z.object({
  kind: z.enum(['proposal', 'delivery']),
  entity_id: id,
  revision: z.number().int().positive(),
  record_mode: z.enum(['live', 'test']),
  payload_digest: digest,
  approval_id: id,
  task_id: id,
  operation_digest: digest,
  review: z.record(z.string(), z.unknown()),
  canonical_review_json: z.string().max(200000).optional(),
});
export type RevenueApprovalDetails = z.infer<typeof revenueDetailsSchema>;

/** Compatible with Python canonical_json: sorted keys, UTF-8, integer-only review values. */
export function canonicalReview(value: unknown, depth = 0): string {
  if (depth > 32) throw new Error('Review nesting exceeds its limit.');
  if (value === null || typeof value === 'string' || typeof value === 'boolean')
    return JSON.stringify(value);
  if (typeof value === 'number' && Number.isSafeInteger(value)) return JSON.stringify(value);
  if (Array.isArray(value))
    return `[${value.map(item => canonicalReview(item, depth + 1)).join(',')}]`;
  if (typeof value !== 'object' || !value) throw new Error('The review is not canonical JSON.');
  const row = value as Record<string, unknown>;
  const keys = Object.keys(row).sort((left, right) => {
    const a = Array.from(left, item => item.codePointAt(0)!);
    const b = Array.from(right, item => item.codePointAt(0)!);
    for (let index = 0; index < Math.min(a.length, b.length); index++) {
      if (a[index] !== b[index]) return a[index] - b[index];
    }
    return a.length - b.length;
  });
  return `{${keys.map(key => `${JSON.stringify(key)}:${canonicalReview(row[key], depth + 1)}`).join(',')}}`;
}

export async function verifyRevenueApproval(approval: {
  id: string;
  task_id: string;
  operation: string;
  operation_digest: string;
  target_resource: string;
  canonical_arguments?: Record<string, unknown>;
  revenue_details?: Record<string, unknown> | null;
}): Promise<RevenueApprovalDetails | null> {
  try {
    const parsed = revenueDetailsSchema.safeParse(approval.revenue_details);
    if (!parsed.success) return null;
    const detail = parsed.data;
    if (
      approval.operation !== `revenue:${detail.kind}` ||
      detail.approval_id !== approval.id ||
      detail.task_id !== approval.task_id ||
      detail.operation_digest !== approval.operation_digest ||
      detail.review.recipient !== approval.target_resource
    )
      return null;
    const encoded = canonicalReview(detail.review);
    if (detail.canonical_review_json !== undefined && encoded !== detail.canonical_review_json)
      return null;
    if (!(await matchesSha256(new TextEncoder().encode(encoded), detail.payload_digest)))
      return null;
    // Ordinary canonical_arguments may be redacted for display. Rebuild the full
    // Supervisor operation binding from the separately authenticated frozen review.
    const operation = canonicalReview({
      operation: approval.operation,
      target: approval.target_resource,
      arguments: {
        revenue: {
          kind: detail.kind,
          entity_id: detail.entity_id,
          revision: detail.revision,
          record_mode: detail.record_mode,
          payload_digest: detail.payload_digest,
        },
        review: detail.review,
      },
    });
    if (!(await matchesSha256(new TextEncoder().encode(operation), approval.operation_digest)))
      return null;
    return detail;
  } catch {
    return null;
  }
}
