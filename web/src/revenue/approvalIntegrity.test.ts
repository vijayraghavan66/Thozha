import { createHash, webcrypto } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { canonicalReview, verifyRevenueApproval } from './approvalIntegrity';
import { approvalId, proposalId, taskId, testProposal } from './revenue.test-fixtures';

const hash = (value: unknown) => createHash('sha256').update(canonicalReview(value)).digest('hex');
function fixture() {
  const review = {
    recipient: testProposal.recipient,
    scope: testProposal.scope,
    amount_minor: 200000,
    outgoing_message: 'Complete immutable customer message. '.repeat(100),
    attachments: [],
    customer_note: 'தமிழ் — ₹2,000',
  };
  const meta = {
    kind: 'proposal' as const,
    entity_id: proposalId,
    revision: 1,
    record_mode: 'test' as const,
    payload_digest: hash(review),
  };
  const operation = 'revenue:proposal';
  const target = review.recipient;
  const operationDigest = hash({ operation, target, arguments: { revenue: meta, review } });
  return {
    id: approvalId,
    task_id: taskId,
    operation,
    target_resource: target,
    operation_digest: operationDigest,
    canonical_arguments: { revenue: meta, review: { outgoing_message: '[redacted display]' } },
    revenue_details: {
      ...meta,
      approval_id: approvalId,
      task_id: taskId,
      operation_digest: operationDigest,
      review,
      canonical_review_json: canonicalReview(review),
    },
  };
}
beforeEach(() => vi.stubGlobal('crypto', webcrypto));
afterEach(() => vi.unstubAllGlobals());

describe('Revenue approval binding', () => {
  it('verifies the actual Python RevenueStore protocol fixture without losing Unicode or trailing newlines', async () => {
    const actual = JSON.parse(
      readFileSync('../docs/evidence/revenue-review-protocol.json', 'utf8')
    );
    expect(actual.classification).toBe('protocol_test_fixture_only');
    expect(actual.approval_decided).toBe(false);
    expect(actual.execution_performed).toBe(false);
    const verified = await verifyRevenueApproval(actual.approval);
    expect(verified).not.toBeNull();
    expect(verified?.review.outgoing_message).toBe(
      actual.approval.revenue_details.review.outgoing_message
    );
    expect(String(verified?.review.outgoing_message)).toMatch(/\n$/);
    const tampered = structuredClone(actual.approval);
    tampered.revenue_details.review.outgoing_message =
      tampered.revenue_details.review.outgoing_message.trim();
    await expect(verifyRevenueApproval(tampered)).resolves.toBeNull();
  });
  it('checks the full immutable message and operation digest even when ordinary arguments are redacted', async () => {
    const approval = fixture();
    await expect(verifyRevenueApproval(approval)).resolves.toMatchObject({
      review: { outgoing_message: approval.revenue_details.review.outgoing_message },
    });
  });
  it.each(['recipient', 'amount_minor', 'outgoing_message'] as const)(
    'refuses altered %s without reapproval',
    async key => {
      const approval = fixture();
      const review = {
        ...approval.revenue_details.review,
        [key]: key === 'amount_minor' ? 200001 : 'Changed',
      };
      await expect(
        verifyRevenueApproval({
          ...approval,
          revenue_details: { ...approval.revenue_details, review },
        })
      ).resolves.toBeNull();
    }
  );
  it('refuses a recomputed payload hash when the existing operation binds a different revision', async () => {
    const approval = fixture();
    await expect(
      verifyRevenueApproval({
        ...approval,
        revenue_details: { ...approval.revenue_details, revision: 2 },
      })
    ).resolves.toBeNull();
  });
  it('refuses mismatched approval or task metadata', async () => {
    const approval = fixture();
    await expect(
      verifyRevenueApproval({ ...approval, task_id: 'f'.repeat(32) })
    ).resolves.toBeNull();
    await expect(verifyRevenueApproval({ ...approval, id: 'e'.repeat(32) })).resolves.toBeNull();
  });
  it('uses sorted, UTF-8 JSON and rejects values that could lose numeric precision', () => {
    expect(canonicalReview({ z: 'தமிழ்', a: { price: 200000, ok: true } })).toBe(
      '{"a":{"ok":true,"price":200000},"z":"தமிழ்"}'
    );
    expect(() => canonicalReview({ amount: 0.1 })).toThrow();
    expect(() => canonicalReview({ amount: Number.MAX_SAFE_INTEGER + 1 })).toThrow();
  });
});
