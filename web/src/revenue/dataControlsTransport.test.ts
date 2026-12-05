import { describe, expect, it, vi } from 'vitest';
import { createWebApi } from '../api/client';
import { customerId, deviceId } from './revenue.test-fixtures';
import {
  jobId,
  testJobRetention,
  testResearch,
  testRetentionPolicy,
} from './dataControls.test-fixtures';

const mutation = { requester_device_id: deviceId, idempotency_key: 'retention-ui-test-key-0001' };

describe('Revenue retention and research transport', () => {
  it('binds policy reads and writes to the exact customer, mode, previous revision and policy digest', async () => {
    const updated = {
      ...testRetentionPolicy,
      revision: 1,
      source_retention_days: 2,
      policy_digest: 'e'.repeat(64),
    };
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json(testRetentionPolicy))
      .mockResolvedValueOnce(Response.json(updated));
    const api = createWebApi(fetcher).authorized('csrf-fixture', vi.fn());
    await expect(api.revenueCustomerRetention(customerId, deviceId, 'test')).resolves.toEqual(
      testRetentionPolicy
    );
    expect(fetcher.mock.calls[0][0]).toBe(
      `/v1/web/revenue/customers/${customerId}/retention?requester_device_id=${deviceId}`
    );
    const body = {
      ...mutation,
      expected_revision: 0,
      expected_policy_digest: testRetentionPolicy.policy_digest,
      source_retention_days: 2,
    };
    await expect(api.updateRevenueCustomerRetention(customerId, 'test', body)).resolves.toEqual(
      updated
    );
    const [url, options] = fetcher.mock.calls[1];
    expect(url).toBe(`/v1/web/revenue/customers/${customerId}/retention`);
    expect(JSON.parse(String(options?.body))).toEqual(body);
    expect(new Headers(options?.headers).get('X-Thozha-CSRF')).toBe('csrf-fixture');
    expect(options).toMatchObject({
      method: 'POST',
      credentials: 'same-origin',
      redirect: 'error',
      cache: 'no-store',
    });
  });

  it.each([{ customer_id: 'f'.repeat(32) }, { record_mode: 'live' }, { source_retention_days: 8 }])(
    'rejects a foreign or out-of-bounds customer policy: %j',
    async changed => {
      const api = createWebApi(
        vi
          .fn<typeof fetch>()
          .mockResolvedValue(Response.json({ ...testRetentionPolicy, ...changed }))
      ).authorized('csrf', vi.fn());
      await expect(
        api.revenueCustomerRetention(customerId, deviceId, 'test')
      ).rejects.toMatchObject({ kind: 'protocol' });
    }
  );

  it('does not accept a changed-revision or different-duration policy update receipt', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        Response.json({ ...testRetentionPolicy, revision: 2, source_retention_days: 2 })
      )
      .mockResolvedValueOnce(
        Response.json({ ...testRetentionPolicy, revision: 1, source_retention_days: 3 })
      );
    const api = createWebApi(fetcher).authorized('csrf', vi.fn());
    const body = {
      ...mutation,
      expected_revision: 0,
      expected_policy_digest: testRetentionPolicy.policy_digest,
      source_retention_days: 2,
    };
    await expect(
      api.updateRevenueCustomerRetention(customerId, 'test', body)
    ).rejects.toMatchObject({ kind: 'protocol' });
    await expect(
      api.updateRevenueCustomerRetention(customerId, 'test', body)
    ).rejects.toMatchObject({ kind: 'protocol' });
  });

  it.each([
    { job_id: 'f'.repeat(32) },
    { policy_digest: 'f'.repeat(64) },
    { record_mode: 'live' },
    { state: 'cleanup_pending', cleanup_complete: true },
    { expired: true, execution_allowed: true },
  ])('rejects inconsistent or mismatched cleanup state: %j', async changed => {
    const api = createWebApi(
      vi.fn<typeof fetch>().mockResolvedValue(Response.json({ ...testJobRetention, ...changed }))
    ).authorized('csrf', vi.fn());
    await expect(api.revenueJobRetention(jobId, deviceId)).rejects.toMatchObject({
      kind: 'protocol',
    });
  });

  it('preserves pending cleanup instead of interpreting an accepted intent as deletion', async () => {
    const pending = {
      ...testJobRetention,
      state: 'cleanup_pending',
      execution_allowed: false,
      blockers: ['worker_unreachable'],
    };
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(Response.json(pending, { status: 202 }));
    const api = createWebApi(fetcher).authorized('csrf', vi.fn());
    const body = { ...mutation, expected_policy_digest: testRetentionPolicy.policy_digest };
    await expect(api.cleanupRevenueJobSource(jobId, body)).resolves.toMatchObject({
      state: 'cleanup_pending',
      cleanup_complete: false,
    });
    expect(fetcher.mock.calls[0][0]).toBe(`/v1/web/revenue/jobs/${jobId}/cleanup-source`);
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual(body);
  });

  it('posts only explicit owner-selected research bound to the accepted proposal', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(Response.json(testResearch, { status: 202 }));
    const api = createWebApi(fetcher).authorized('csrf', vi.fn());
    const body = {
      ...mutation,
      expected_proposal_digest: testResearch.proposal_digest,
      question: testResearch.question,
      repositories: testResearch.repositories,
    };
    expect(fetcher).not.toHaveBeenCalled();
    await expect(api.requestRevenueJobResearch(jobId, 'test', body)).resolves.toEqual(testResearch);
    expect(fetcher.mock.calls[0][0]).toBe(`/v1/web/revenue/jobs/${jobId}/research`);
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual(body);
    expect(new Headers(fetcher.mock.calls[0][1]?.headers).get('X-Thozha-CSRF')).toBe('csrf');
  });

  it.each([
    { record_mode: 'live' },
    { proposal_digest: 'f'.repeat(64) },
    { question: 'Another question' },
    { repositories: ['https://github.com/other/project'] },
  ])('refuses research response substitution: %j', async changed => {
    const api = createWebApi(
      vi.fn<typeof fetch>().mockResolvedValue(Response.json({ ...testResearch, ...changed }))
    ).authorized('csrf', vi.fn());
    await expect(
      api.requestRevenueJobResearch(jobId, 'test', {
        ...mutation,
        expected_proposal_digest: testResearch.proposal_digest,
        question: testResearch.question,
        repositories: testResearch.repositories,
      })
    ).rejects.toMatchObject({ kind: 'protocol' });
  });

  it('rejects child progress belonging to another research parent', async () => {
    const response = {
      ...testResearch,
      children: [{ ...testResearch.children![0], parent_task_id: 'f'.repeat(32) }],
    };
    const api = createWebApi(
      vi.fn<typeof fetch>().mockResolvedValue(Response.json(response))
    ).authorized('csrf', vi.fn());
    await expect(api.revenueJobResearch(jobId, deviceId)).rejects.toMatchObject({
      kind: 'protocol',
    });
  });
});
