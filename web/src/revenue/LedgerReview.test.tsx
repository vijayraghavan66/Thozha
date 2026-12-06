import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { WebApiError, type WorkspaceApi } from '../api/client';
import type { RevenueLedgerEntry } from '../api/revenue';
import { LedgerReview } from './LedgerReview';
import { created, deviceId } from './revenue.test-fixtures';

const entry: RevenueLedgerEntry = {
  id: 'a'.repeat(32),
  created_at: created,
  updated_at: created,
  revision: 2,
  payload_digest: 'b'.repeat(64),
  job_id: null,
  kind: 'infrastructure_expense',
  amount_minor: 1234,
  currency: 'INR',
  status: 'unverified',
  occurred_at: created,
  evidence_reference: '',
  evidence_sha256: null,
  note: 'Disposable test evidence.',
  record_mode: 'test',
};

function setup(value = entry, stale = false) {
  const api = {
    revenueLedgerEntry: stale
      ? vi.fn().mockRejectedValue(new WebApiError('http', 409))
      : vi.fn().mockResolvedValue(value),
    confirmRevenueLedgerEntry: vi
      .fn()
      .mockResolvedValue({ ...value, status: 'confirmed', revision: 3 }),
    createRevenueLedgerEntry: vi.fn(),
  } as unknown as WorkspaceApi;
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  if (stale) cache.setQueryData(['revenue', deviceId, 'ledger', entry.id], value);
  render(
    <QueryClientProvider client={cache}>
      <LedgerReview api={api} device={deviceId} id={entry.id} connected done={vi.fn()} />
    </QueryClientProvider>
  );
  return api;
}

describe('Existing ledger evidence confirmation', () => {
  it('reads the exact entry and confirms its revision/hash without resending or changing the financial payload', async () => {
    const user = userEvent.setup();
    const api = setup();
    const button = await screen.findByRole('button', { name: "Confirm this entry's evidence" });
    expect(screen.getByText('₹12.34')).toBeVisible();
    expect(screen.getByText('No related job')).toBeVisible();
    expect(api.revenueLedgerEntry).toHaveBeenCalledWith(entry.id, deviceId, expect.anything());
    fireEvent.submit(button.closest('form')!);
    expect(api.confirmRevenueLedgerEntry).not.toHaveBeenCalled();
    await user.type(screen.getByLabelText('Source evidence reference'), 'simulated-receipt-123');
    await user.type(screen.getByLabelText('Source evidence SHA-256'), 'd'.repeat(64));
    await user.click(screen.getByRole('checkbox'));
    await user.click(button);
    await waitFor(() => expect(api.confirmRevenueLedgerEntry).toHaveBeenCalledOnce());
    expect(vi.mocked(api.confirmRevenueLedgerEntry).mock.calls[0]).toEqual([
      entry.id,
      {
        requester_device_id: deviceId,
        idempotency_key: expect.any(String),
        expected_revision: 2,
        expected_payload_digest: entry.payload_digest,
        evidence_reference: 'simulated-receipt-123',
        evidence_sha256: 'd'.repeat(64),
        owner_verified: true,
      },
    ]);
    expect(api.createRevenueLedgerEntry).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('Amount (INR)')).not.toBeInTheDocument();
  });

  it('does not offer a new confirmation for an already confirmed entry', async () => {
    const api = setup({ ...entry, status: 'confirmed' });
    await screen.findByText(/already has owner-verified evidence/);
    expect(
      screen.queryByRole('button', { name: "Confirm this entry's evidence" })
    ).not.toBeInTheDocument();
    expect(api.confirmRevenueLedgerEntry).not.toHaveBeenCalled();
  });

  it('disables a cached entry when its exact refresh fails', async () => {
    const api = setup(entry, true);
    await screen.findByText(/Confirmation is disabled until the current entry is available/);
    expect(screen.getByRole('button', { name: "Confirm this entry's evidence" })).toBeDisabled();
    expect(screen.getByLabelText('Source evidence reference')).toBeDisabled();
    expect(api.confirmRevenueLedgerEntry).not.toHaveBeenCalled();
  });
});
