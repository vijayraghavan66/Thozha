import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import type { WorkspaceApi } from '../api/client';
import type { RevenueDashboard } from '../api/revenue';
import RevenueWorkspace from './RevenueWorkspace';
import { deviceId, emptyDashboard, testCustomer, testProposal } from './revenue.test-fixtures';
import { noResearch, testJobRetention } from './dataControls.test-fixtures';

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

function setup(
  data = emptyDashboard(),
  extras: Partial<WorkspaceApi> = {},
  devices = [{ device_id: deviceId, device_name: 'Fixture owner device' }]
) {
  const api = {
    listDevices: vi.fn().mockResolvedValue({ devices }),
    revenueDashboard: vi.fn().mockResolvedValue(data),
    createRevenueCustomer: vi.fn().mockResolvedValue(testCustomer),
    reviewRevenuePolicy: vi.fn().mockResolvedValue({ policy: data.policy }),
    startRevenueJob: vi.fn(),
    searchRevenueUpwork: vi.fn(),
    ...extras,
  } as unknown as WorkspaceApi;
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={cache}>
      <RevenueWorkspace api={api} connected />
    </QueryClientProvider>
  );
  return { api, view, cache };
}

describe('Revenue workspace manual flows', () => {
  it('shows server actuals separately from forecasts and excludes test records without inventing balances', async () => {
    const data = emptyDashboard();
    data.metrics.forecast_profit_minor = 80000;
    data.metrics.test_record_count = 3;
    data.customers = [testCustomer];
    data.proposals = [testProposal];
    setup(data);
    await screen.findByText('WEEKLY PROFIT BEFORE TAX');
    const actual = screen.getByText('WEEKLY PROFIT BEFORE TAX').parentElement!;
    expect(within(actual).getByText('₹0.00')).toBeVisible();
    const forecast = screen.getByText('FORECAST PROFIT').parentElement!;
    expect(within(forecast).getByText('₹800.00')).toBeVisible();
    expect(screen.getByText('3 test records excluded from actuals')).toBeVisible();
    expect(screen.getByText(/No verified balance snapshot/)).toBeVisible();
    expect(screen.getByRole('progressbar')).toHaveAttribute('value', '0');
  });

  it('records a manual customer for the selected owner in explicitly shown test mode', async () => {
    const user = userEvent.setup();
    let complete!: (value: typeof testCustomer) => void;
    const { api } = setup(emptyDashboard(), {
      createRevenueCustomer: vi.fn().mockImplementation(
        () =>
          new Promise(resolve => {
            complete = resolve;
          })
      ),
    });
    await user.click(await screen.findByRole('button', { name: 'Add customer' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByLabelText('Record mode')).toHaveValue('test');
    await user.type(within(dialog).getByLabelText('Customer name'), 'Disposable intake fixture');
    await user.type(
      within(dialog).getByLabelText(/Contact or customer reference/),
      'fixture.invalid'
    );
    await user.click(within(dialog).getByRole('button', { name: 'Save customer' }));
    await waitFor(() => expect(api.createRevenueCustomer).toHaveBeenCalledOnce());
    expect(vi.mocked(api.createRevenueCustomer).mock.calls[0][0]).toMatchObject({
      name: 'Disposable intake fixture',
      contact: 'fixture.invalid',
      record_mode: 'test',
      requester_device_id: deviceId,
      idempotency_key: expect.any(String),
    });
    expect(api.searchRevenueUpwork).not.toHaveBeenCalled();
    expect(within(dialog).getByRole('button', { name: 'Close Add customer' })).toBeDisabled();
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(dialog).toBeInTheDocument();
    await act(async () => complete(testCustomer));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('requires all five explicit policy acknowledgments before recording the review', async () => {
    const user = userEvent.setup();
    const { api } = setup();
    await user.click(
      await screen.findByRole('button', {
        name: 'Review employment, contract and data obligations',
      })
    );
    const dialog = screen.getByRole('dialog');
    const checks = within(dialog).getAllByRole('checkbox');
    expect(checks).toHaveLength(5);
    for (const check of checks) expect(check).not.toBeChecked();
    const form = checks[0].closest('form')!;
    fireEvent.submit(form);
    expect(api.reviewRevenuePolicy).not.toHaveBeenCalled();
    for (const check of checks) await user.click(check);
    fireEvent.submit(form);
    await waitFor(() => expect(api.reviewRevenuePolicy).toHaveBeenCalledOnce());
    expect(vi.mocked(api.reviewRevenuePolicy).mock.calls[0][0]).toMatchObject({
      requester_device_id: deviceId,
      employment_review_confirmed: true,
      contract_review_confirmed: true,
      tax_review_confirmed: true,
      marketplace_review_confirmed: true,
      customer_data_authorized: true,
    });
  });

  it('ignores a late dashboard response after switching requester devices', async () => {
    const user = userEvent.setup();
    const other = 'f'.repeat(32);
    let resolveOld!: (value: RevenueDashboard) => void;
    const revenueDashboard = vi.fn().mockImplementation((requested: string) =>
      requested === deviceId
        ? new Promise<RevenueDashboard>(resolve => {
            resolveOld = resolve;
          })
        : Promise.resolve(emptyDashboard(other))
    );
    const { api } = setup(emptyDashboard(), { revenueDashboard }, [
      { device_id: deviceId, device_name: 'First owner' },
      { device_id: other, device_name: 'Second owner' },
    ]);
    const picker = await screen.findByLabelText('Business requester device');
    await screen.findByRole('option', { name: /First owner/ });
    await user.selectOptions(picker, deviceId);
    await waitFor(() =>
      expect(api.revenueDashboard).toHaveBeenCalledWith(deviceId, expect.anything())
    );
    await user.selectOptions(picker, other);
    await screen.findByText('WEEKLY PROFIT BEFORE TAX');
    const old = emptyDashboard();
    old.customers = [testCustomer];
    old.metrics.weekly_profit_minor = 999999;
    await act(async () => resolveOld(old));
    expect(screen.queryByText('₹9,999.99')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Customers' }));
    expect(screen.queryByText(testCustomer.name)).not.toBeInTheDocument();
  });

  it.each([false, true])(
    'binds initial start or explicit bounded retry (%s) to the customer, mode and accepted proposal digest',
    async retry => {
      const user = userEvent.setup();
      const data = emptyDashboard();
      const job = {
        id: '9'.repeat(32),
        record_mode: 'test' as const,
        created_at: data.generated_at,
        updated_at: data.generated_at,
        proposal_id: testProposal.id,
        customer_id: testCustomer.id,
        title: 'Simulated accepted job',
        amount_minor: 200000,
        currency: 'INR' as const,
        deadline_at: testProposal.deadline_at,
        status: retry ? 'needs_review' : 'accepted',
        task_id: retry ? '8'.repeat(32) : null,
        task_idempotency_key: null,
        input_revision: null,
        candidate_digest: null,
        attempts: retry ? 1 : 0,
        max_attempts: 3,
        blockers: [],
        acceptance_evidence: {
          reference: 'simulated acceptance',
          sha256: 'c'.repeat(64),
          owner_verified: true as const,
          accepted_payload_digest: testProposal.payload_digest,
        },
      };
      data.jobs = [job];
      data.workspace_presets = [
        {
          id: 'correct',
          name: 'Exact customer test workspace',
          customer_id: job.customer_id,
          record_mode: 'test',
        },
        {
          id: 'foreign',
          name: 'Other customer workspace',
          customer_id: 'f'.repeat(32),
          record_mode: 'test',
        },
        {
          id: 'wrong-mode',
          name: 'Live workspace',
          customer_id: job.customer_id,
          record_mode: 'live',
        },
      ];
      data.health.worker = data.health.execution = {
        status: 'configured_unverified',
        message: 'Execution preflight is checked on start.',
      };
      const { api } = setup(data, {
        revenueJob: vi.fn().mockResolvedValue(job),
        revenueJobRetention: vi.fn().mockResolvedValue(testJobRetention),
        revenueJobResearch: vi.fn().mockResolvedValue(noResearch),
        startRevenueJob: vi
          .fn()
          .mockResolvedValue({ ...job, status: 'running', task_id: '8'.repeat(32) }),
      });
      await user.click(await screen.findByRole('button', { name: 'Jobs' }));
      await user.click(screen.getByRole('button', { name: 'Open job' }));
      const select = await screen.findByLabelText('Isolated customer workspace');
      expect(api.startRevenueJob).not.toHaveBeenCalled();
      if (retry)
        expect(screen.getByText(/A bounded retry requires a terminal prior task/)).toBeVisible();
      expect(
        screen.queryByRole('option', { name: 'Other customer workspace' })
      ).not.toBeInTheDocument();
      expect(screen.queryByRole('option', { name: 'Live workspace' })).not.toBeInTheDocument();
      await user.selectOptions(select, 'correct');
      await user.click(
        screen.getByRole('button', {
          name: retry ? 'Start bounded retry' : 'Start isolated job execution',
        })
      );
      await waitFor(() => expect(api.startRevenueJob).toHaveBeenCalledOnce());
      expect(vi.mocked(api.startRevenueJob).mock.calls[0]).toEqual([
        job.id,
        {
          requester_device_id: deviceId,
          workspace_preset_id: 'correct',
          expected_proposal_digest: job.acceptance_evidence.accepted_payload_digest,
          idempotency_key: expect.any(String),
        },
      ]);
    }
  );
});
