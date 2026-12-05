import { describe, expect, it, vi } from 'vitest';
import { createWebApi, WebApiError } from './client';
import { revenueProposalPayloadSchema } from './revenue';
import {
  customerId,
  deviceId,
  emptyDashboard,
  testCustomer,
  testOpportunity,
  testProposal,
} from '../revenue/revenue.test-fixtures';

describe('Revenue Web transport contract', () => {
  it('binds dashboard reads to the selected device and refuses another device response', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json(emptyDashboard()))
      .mockResolvedValueOnce(Response.json(emptyDashboard('f'.repeat(32))));
    const api = createWebApi(fetcher).authorized('csrf-fixture', vi.fn());
    await expect(api.revenueDashboard(deviceId)).resolves.toMatchObject({
      requester_device_id: deviceId,
    });
    expect(fetcher.mock.calls[0][0]).toBe(
      `/v1/web/revenue/dashboard?requester_device_id=${deviceId}`
    );
    expect(fetcher.mock.calls[0][1]).toMatchObject({
      credentials: 'same-origin',
      mode: 'same-origin',
      redirect: 'error',
    });
    await expect(api.revenueDashboard(deviceId)).rejects.toMatchObject({ kind: 'protocol' });
  });

  it('preserves exact integer money, requester and idempotency key with CSRF on writes', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(Response.json(testProposal, { status: 201 }));
    const api = createWebApi(fetcher).authorized('csrf-fixture', vi.fn());
    const input = {
      ...revenueProposalPayloadSchema.parse(testProposal),
      opportunity_id: testProposal.opportunity_id,
      requester_device_id: deviceId,
      idempotency_key: 'proposal-key-0000000001',
      amount_minor: 199999,
    };
    await api.createRevenueProposal(input);
    const [url, options] = fetcher.mock.calls[0];
    expect(url).toBe('/v1/web/revenue/proposals');
    expect(options?.method).toBe('POST');
    expect(new Headers(options?.headers).get('X-Thozha-CSRF')).toBe('csrf-fixture');
    expect(JSON.parse(String(options?.body))).toMatchObject({
      amount_minor: 199999,
      requester_device_id: deviceId,
      idempotency_key: input.idempotency_key,
    });
  });

  it('refuses a detail response for a different entity', async () => {
    const api = createWebApi(
      vi
        .fn<typeof fetch>()
        .mockResolvedValue(Response.json({ ...testCustomer, id: 'f'.repeat(32) }))
    ).authorized('csrf', vi.fn());
    await expect(api.revenueCustomer(customerId, deviceId)).rejects.toBeInstanceOf(WebApiError);
  });

  it('treats unsupported dashboard currency and malformed counters as protocol errors', async () => {
    const invalid = emptyDashboard();
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        Response.json({ ...invalid, metrics: { ...invalid.metrics, currency: 'USD' } })
      )
      .mockResolvedValueOnce(
        Response.json({ ...invalid, metrics: { ...invalid.metrics, weekly_profit_minor: 12.5 } })
      );
    const api = createWebApi(fetcher).authorized('csrf', vi.fn());
    await expect(api.revenueDashboard(deviceId)).rejects.toMatchObject({ kind: 'protocol' });
    await expect(api.revenueDashboard(deviceId)).rejects.toMatchObject({ kind: 'protocol' });
  });

  it('retains integer activity IDs and absent evidence on unverified ledger records', async () => {
    const data = emptyDashboard();
    data.customers = [{ ...testCustomer, name: 'N'.repeat(240) }];
    data.opportunities = [
      {
        ...testOpportunity,
        language: 'javascript',
        assessment: {
          eligible: false,
          score: 0,
          reasons: ['Unsupported language.'],
          forecast_profit_minor: 0,
        },
      },
    ];
    data.activity = [
      {
        id: 3,
        entity_type: 'customer',
        entity_id: customerId,
        event: 'customer.created',
        created_at: data.generated_at,
        record_mode: 'test',
        summary: 'Test customer recorded.',
      },
    ];
    data.ledger = [
      {
        id: 'a'.repeat(32),
        revision: 1,
        payload_digest: 'a'.repeat(64),
        created_at: data.generated_at,
        updated_at: data.generated_at,
        job_id: null,
        kind: 'infrastructure_expense',
        amount_minor: 100,
        currency: 'INR',
        status: 'unverified',
        occurred_at: data.generated_at,
        evidence_reference: '',
        evidence_sha256: null,
        note: '',
        record_mode: 'test',
      },
    ];
    const api = createWebApi(
      vi.fn<typeof fetch>().mockResolvedValue(Response.json(data))
    ).authorized('csrf', vi.fn());
    await expect(api.revenueDashboard(deviceId)).resolves.toMatchObject({
      activity: [{ id: 3 }],
      ledger: [{ evidence_sha256: null }],
      opportunities: [{ language: 'javascript', assessment: { eligible: false } }],
    });
  });

  it('makes only an explicit owner search and rejects ranked, persisted or mismatched provider responses', async () => {
    const response = {
      provider: 'upwork_graphql',
      source_attribution: 'Upwork official GraphQL API',
      source_endpoint: 'https://api.upwork.com/graphql',
      retrieved_at: emptyDashboard().generated_at,
      search_expression: 'python unittest',
      sort_order: 'RECENCY',
      max_results: 5,
      items: [],
      persisted: false,
      ranked: false,
    };
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json(response))
      .mockResolvedValueOnce(Response.json({ ...response, ranked: true }))
      .mockResolvedValueOnce(Response.json({ ...response, persisted: true }))
      .mockResolvedValueOnce(
        Response.json({ ...response, search_expression: 'different criteria' })
      );
    const api = createWebApi(fetcher).authorized('csrf', vi.fn());
    expect(fetcher).not.toHaveBeenCalled();
    const input = {
      requester_device_id: deviceId,
      idempotency_key: 'search-fixture-key',
      owner_directed: true as const,
      search_expression: response.search_expression,
    };
    await expect(api.searchRevenueUpwork(input)).resolves.toMatchObject({
      ranked: false,
      persisted: false,
    });
    expect(fetcher.mock.calls[0][0]).toBe('/v1/web/revenue/providers/upwork/search');
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual(input);
    for (let index = 0; index < 3; index++)
      await expect(api.searchRevenueUpwork(input)).rejects.toMatchObject({ kind: 'protocol' });
  });

  it('confirms existing ledger evidence through the exact record route with its immutable revision binding', async () => {
    const entry = {
      id: 'a'.repeat(32),
      created_at: emptyDashboard().generated_at,
      updated_at: emptyDashboard().generated_at,
      revision: 2,
      payload_digest: 'b'.repeat(64),
      job_id: null,
      kind: 'infrastructure_expense',
      amount_minor: 1234,
      currency: 'INR',
      status: 'confirmed',
      occurred_at: emptyDashboard().generated_at,
      evidence_reference: 'simulated-evidence',
      evidence_sha256: 'c'.repeat(64),
      note: '',
      record_mode: 'test',
    };
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(Response.json(entry));
    const api = createWebApi(fetcher).authorized('csrf-fixture', vi.fn());
    const input = {
      requester_device_id: deviceId,
      idempotency_key: 'ledger-confirm-key-0001',
      expected_revision: 1,
      expected_payload_digest: 'a'.repeat(64),
      evidence_reference: entry.evidence_reference,
      evidence_sha256: entry.evidence_sha256,
      owner_verified: true as const,
    };
    await expect(api.confirmRevenueLedgerEntry(entry.id, input)).resolves.toMatchObject({
      id: entry.id,
      status: 'confirmed',
      revision: 2,
    });
    expect(fetcher.mock.calls[0][0]).toBe(`/v1/web/revenue/ledger/${entry.id}/confirm`);
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual(input);
    expect(new Headers(fetcher.mock.calls[0][1]?.headers).get('X-Thozha-CSRF')).toBe(
      'csrf-fixture'
    );
  });
});
