import { webcrypto } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createWebApi } from '../api/client';
import { attachmentResponse, attachmentText, importedFile } from './attachment.test-fixtures';
import { customerId, deviceId, taskId, testProposal } from './revenue.test-fixtures';

beforeEach(() => vi.stubGlobal('crypto', webcrypto));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const input = {
  requester_device_id: deviceId,
  idempotency_key: 'attachment-test-key-0001',
  customer_id: customerId,
  record_mode: 'test' as const,
  filename: importedFile.filename,
  sha256: importedFile.sha256,
  content_base64: btoa(attachmentText),
  retention_hours: 24,
};

describe('Revenue attachment HTTP boundary', () => {
  it('imports only the explicit scoped bytes and preserves CSRF and idempotency', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(Response.json(importedFile, { status: 201 }));
    const api = createWebApi(fetcher).authorized('csrf-fixture', vi.fn());
    expect(fetcher).not.toHaveBeenCalled();
    await expect(api.importRevenueAttachment(input)).resolves.toEqual(importedFile);
    const [url, options] = fetcher.mock.calls[0];
    expect(url).toBe('/v1/web/revenue/attachments');
    expect(JSON.parse(String(options?.body))).toEqual(input);
    expect(options).toMatchObject({
      method: 'POST',
      credentials: 'same-origin',
      mode: 'same-origin',
      redirect: 'error',
      cache: 'no-store',
    });
    expect(new Headers(options?.headers).get('X-Thozha-CSRF')).toBe('csrf-fixture');
  });

  it.each([
    { customer_id: 'f'.repeat(32) },
    { record_mode: 'live' },
    { sha256: 'f'.repeat(64) },
    { filename: 'changed.txt' },
    { size_bytes: importedFile.size_bytes + 1 },
  ])('refuses an import receipt that does not bind the exact request: %j', async changed => {
    const api = createWebApi(
      vi.fn<typeof fetch>().mockResolvedValue(Response.json({ ...importedFile, ...changed }))
    ).authorized('csrf', vi.fn());
    await expect(api.importRevenueAttachment(input)).rejects.toMatchObject({ kind: 'protocol' });
  });

  it('binds the list to the customer, selected device and immutable record mode', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ attachments: [importedFile] }))
      .mockResolvedValueOnce(
        Response.json({ attachments: [{ ...importedFile, customer_id: 'f'.repeat(32) }] })
      )
      .mockResolvedValueOnce(
        Response.json({ attachments: [{ ...importedFile, record_mode: 'live' }] })
      )
      .mockResolvedValueOnce(Response.json({ attachments: [importedFile, importedFile] }));
    const api = createWebApi(fetcher).authorized('csrf', vi.fn());
    await expect(api.revenueCustomerAttachments(customerId, deviceId, 'test')).resolves.toEqual({
      attachments: [importedFile],
    });
    expect(fetcher.mock.calls[0][0]).toBe(
      `/v1/web/revenue/customers/${customerId}/attachments?requester_device_id=${deviceId}`
    );
    for (let index = 0; index < 3; index++)
      await expect(
        api.revenueCustomerAttachments(customerId, deviceId, 'test')
      ).rejects.toMatchObject({ kind: 'protocol' });
  });

  it('refuses over-limit or noncanonical binary data before a request', async () => {
    const fetcher = vi.fn<typeof fetch>();
    const api = createWebApi(fetcher).authorized('csrf', vi.fn());
    await expect(
      api.importRevenueAttachment({ ...input, content_base64: 'Zg==\n' })
    ).rejects.toMatchObject({ kind: 'protocol' });
    expect(() => api.importRevenueAttachment({ ...input, retention_hours: 169 })).toThrow();
    await expect(
      api.importRevenueAttachment({ ...input, content_base64: btoa('x'.repeat(32769)) })
    ).rejects.toMatchObject({ kind: 'protocol' });
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('downloads bounded exact-hash bytes as a non-previewed attachment through the authenticated transport', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(attachmentResponse());
    const api = createWebApi(fetcher).authorized('csrf', vi.fn());
    const blob = await api.downloadRevenueAttachment(importedFile, deviceId);
    expect(blob.type).toBe('application/octet-stream');
    expect(blob.size).toBe(importedFile.size_bytes);
    expect(fetcher.mock.calls[0][0]).toBe(
      `/v1/web/revenue/attachments/${importedFile.artifact_id}/download?requester_device_id=${deviceId}`
    );
    expect(new Headers(fetcher.mock.calls[0][1]?.headers).get('Accept')).toBe(
      'application/octet-stream'
    );
    expect(fetcher.mock.calls[0][1]).toMatchObject({
      credentials: 'same-origin',
      redirect: 'error',
      cache: 'no-store',
    });
  });

  it.each([
    ['same-length altered bytes', 'x'.repeat(importedFile.size_bytes), {}],
    ['truncated bytes', attachmentText.slice(1), {}],
    ['oversized stream', attachmentText + 'x', {}],
    ['inline content', attachmentText, { 'content-disposition': 'inline' }],
    ['unsafe content type', attachmentText, { 'content-type': 'application/pdf' }],
    ['missing no-sniff', attachmentText, { 'x-content-type-options': '' }],
    ['cacheable response', attachmentText, { 'cache-control': 'public' }],
  ] as const)('refuses %s before exposing a download', async (_name, text, headers) => {
    const api = createWebApi(
      vi.fn<typeof fetch>().mockResolvedValue(attachmentResponse(text, headers))
    ).authorized('csrf', vi.fn());
    await expect(api.downloadRevenueAttachment(importedFile, deviceId)).rejects.toMatchObject({
      kind: 'integrity',
    });
  });

  it('refuses expired metadata without fetching and an abort even if a transport returns late bytes', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(attachmentResponse());
    const api = createWebApi(fetcher).authorized('csrf', vi.fn());
    await expect(
      api.downloadRevenueAttachment(
        { ...importedFile, created_at: '2020-01-01T00:00:00Z', expires_at: '2021-01-01T00:00:00Z' },
        deviceId
      )
    ).rejects.toMatchObject({ kind: 'integrity' });
    expect(fetcher).not.toHaveBeenCalled();
    const controller = new AbortController();
    controller.abort();
    await expect(
      api.downloadRevenueAttachment(importedFile, deviceId, controller.signal)
    ).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('retains the delivery archive expiry in typed detail for visible review', async () => {
    const fixture = {
      ...testProposal,
      job_id: 'b'.repeat(32),
      execution_task_id: taskId,
      candidate_digest: 'a'.repeat(64),
      input_revision: 'b'.repeat(64),
      artifact_expires_at: importedFile.expires_at,
      limitations: [],
      verification: {},
    };
    const api = createWebApi(
      vi.fn<typeof fetch>().mockResolvedValue(Response.json(fixture))
    ).authorized('csrf', vi.fn());
    await expect(api.revenueDelivery(fixture.id, deviceId)).resolves.toHaveProperty(
      'artifact_expires_at',
      importedFile.expires_at
    );
  });
});
