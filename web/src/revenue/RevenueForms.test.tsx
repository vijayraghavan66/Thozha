import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import type { WorkspaceApi } from '../api/client';
import { LedgerForm, ProposalForm } from './RevenueForms';
import { deviceId, testOpportunity, testProposal } from './revenue.test-fixtures';

function view(child: ReactNode) {
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={cache}>{child}</QueryClientProvider>);
}

describe('Revenue exact form payloads', () => {
  it('keeps outgoing Unicode and whitespace exactly and binds a new revision to the prior digest', async () => {
    const api = {
      reviseRevenueProposal: vi.fn().mockResolvedValue(testProposal),
      revenueCustomerAttachments: vi.fn().mockResolvedValue({ attachments: [] }),
    } as unknown as WorkspaceApi;
    view(
      <ProposalForm
        api={api}
        device={deviceId}
        connected
        done={vi.fn()}
        opportunity={testOpportunity}
        current={testProposal}
      />
    );
    const message = '  வணக்கம் — exact message\n\n';
    fireEvent.change(screen.getByLabelText('Complete outgoing message'), {
      target: { value: message },
    });
    fireEvent.change(screen.getByLabelText('Price (INR)'), { target: { value: '1999.99' } });
    fireEvent.submit(screen.getByRole('button', { name: 'Save new revision' }).closest('form')!);
    await waitFor(() => expect(api.reviseRevenueProposal).toHaveBeenCalledOnce());
    const [id, body] = vi.mocked(api.reviseRevenueProposal).mock.calls[0];
    expect(id).toBe(testProposal.id);
    expect(body).toMatchObject({
      requester_device_id: deviceId,
      expected_revision: testProposal.revision,
      expected_payload_digest: testProposal.payload_digest,
      proposal: { outgoing_message: message, amount_minor: 199999 },
    });
    expect(body.proposal).not.toHaveProperty('idempotency_key');
    expect(body.proposal).not.toHaveProperty('requester_device_id');
    expect(body.proposal).not.toHaveProperty('opportunity_id');
  });

  it('does not record a customer payment without its exact job; unverified expenses retain absent evidence', async () => {
    const api = {
      createRevenueLedgerEntry: vi.fn().mockResolvedValue({}),
    } as unknown as WorkspaceApi;
    view(<LedgerForm api={api} device={deviceId} connected done={vi.fn()} jobs={[]} />);
    const form = screen.getByRole('button', { name: 'Save financial record' }).closest('form')!;
    fireEvent.submit(form);
    expect(
      await screen.findByText('Choose the exact job for this financial record.')
    ).toBeVisible();
    expect(api.createRevenueLedgerEntry).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('Record type'), {
      target: { value: 'infrastructure_expense' },
    });
    fireEvent.change(screen.getByLabelText('Amount (INR)'), { target: { value: '12.34' } });
    fireEvent.change(screen.getByLabelText('Occurred at (your local time)'), {
      target: { value: '2026-12-05T10:30' },
    });
    fireEvent.submit(form);
    await waitFor(() => expect(api.createRevenueLedgerEntry).toHaveBeenCalledOnce());
    expect(vi.mocked(api.createRevenueLedgerEntry).mock.calls[0][0]).toMatchObject({
      requester_device_id: deviceId,
      kind: 'infrastructure_expense',
      amount_minor: 1234,
      job_id: null,
      record_mode: 'test',
      status: 'unverified',
      evidence_sha256: null,
      owner_verified: false,
    });
  });
});
