import { readFileSync } from 'node:fs';
import { webcrypto } from 'node:crypto';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { WorkspaceApi } from '../api/client';
import { ApprovalReview } from '../pages/Approvals';

const protocol = JSON.parse(
  readFileSync('../docs/evidence/revenue-review-protocol.json', 'utf8')
) as {
  approval: Awaited<ReturnType<WorkspaceApi['getApproval']>>;
};
const device = 'a'.repeat(32);
beforeAll(() => {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {
    configurable: true,
    value(this: HTMLDialogElement) {
      this.open = true;
    },
  });
  Object.defineProperty(HTMLDialogElement.prototype, 'close', {
    configurable: true,
    value(this: HTMLDialogElement) {
      this.open = false;
    },
  });
});
beforeEach(() => vi.stubGlobal('crypto', webcrypto));
afterEach(() => vi.unstubAllGlobals());

function setup(tamper = false, requester = device) {
  const approval = {
    ...structuredClone(protocol.approval),
    requester_device_id: requester,
    expires_at: new Date(Date.now() + 60_000).toISOString(),
  };
  if (tamper)
    (approval.revenue_details!.review as Record<string, unknown>).outgoing_message =
      'Altered message';
  const api = {
    getApproval: vi.fn().mockResolvedValue(approval),
    decideApproval: vi
      .fn()
      .mockResolvedValue({ status: 'APPROVED', success: true, executed: false }),
  } as unknown as WorkspaceApi;
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={cache}>
      <ApprovalReview
        api={api}
        id={approval.id}
        devices={[
          {
            device_id: device,
            device_name: 'Protocol fixture owner',
            created_at: approval.created_at,
            expires_at: approval.expires_at,
            status: 'active',
          },
        ]}
        expectedRequesterDeviceId={device}
        connected
        close={vi.fn()}
      />
    </QueryClientProvider>
  );
  return { api, approval };
}

describe('Exact Revenue approval decisions', () => {
  it('renders the complete bound review and sends only an explicit exact decision', async () => {
    const user = userEvent.setup();
    const { api, approval } = setup();
    const approve = await screen.findByRole('button', { name: 'Approve this operation' });
    await waitFor(() => expect(approve).toBeEnabled());
    expect(api.decideApproval).not.toHaveBeenCalled();
    expect(screen.getByText('TEST RECORD · NO ACTUAL INCOME')).toBeVisible();
    const message = (approval.revenue_details!.review as Record<string, unknown>).outgoing_message;
    expect(screen.getByText('Complete outgoing message').parentElement!.textContent).toContain(
      message
    );
    await user.click(approve);
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledOnce());
    expect(vi.mocked(api.decideApproval).mock.calls[0]).toEqual([
      approval.id,
      {
        requester_device_id: device,
        task_id: approval.task_id,
        expected_operation_digest: approval.operation_digest,
        decision: 'approve',
        idempotency_key: expect.any(String),
      },
    ]);
    expect(await screen.findByText(/No execution reported/)).toBeVisible();
  });

  it('blocks both decisions if the complete review does not match the approval digest', async () => {
    const { api } = setup(true);
    await screen.findByText(/does not match its approval metadata and SHA-256/);
    expect(screen.getByRole('button', { name: 'Approve this operation' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Reject this operation' })).toBeDisabled();
    expect(api.decideApproval).not.toHaveBeenCalled();
  });

  it('does not reveal another requester review or allow its decision in the selected workspace', async () => {
    const { api } = setup(false, 'b'.repeat(32));
    await screen.findByText(/belongs to a different requester/);
    expect(screen.queryByText('TEST RECORD · NO ACTUAL INCOME')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Approve this operation' })).toBeDisabled();
    expect(api.decideApproval).not.toHaveBeenCalled();
  });
});
