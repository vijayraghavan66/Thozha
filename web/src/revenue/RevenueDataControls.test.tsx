import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { WebApiError, type WorkspaceApi } from '../api/client';
import type { RevenueJob, RevenueJobRetention, RevenueResearchStatus } from '../api/revenue';
import { CustomerRetentionControl, JobDataControls } from './RevenueDataControls';
import { RevenueReviewContent } from './RevenueReviewContent';
import { useRevenueJobSupport } from './useRevenueJobSupport';
import { deviceId, testCustomer, testProposal } from './revenue.test-fixtures';
import {
  noResearch,
  testJob,
  testJobRetention,
  testResearch,
  testRetentionPolicy,
} from './dataControls.test-fixtures';

function harness() {
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={cache}>{children}</QueryClientProvider>
  );
  return { cache, Wrapper };
}
function JobView({
  api,
  job = testJob,
  device = deviceId,
  connected = true,
  actionsReady = true,
}: {
  api: WorkspaceApi;
  job?: RevenueJob;
  device?: string;
  connected?: boolean;
  actionsReady?: boolean;
}) {
  const support = useRevenueJobSupport(api, device, job.id, connected);
  return (
    <>
      <button disabled={!support.executionAllowed(job)}>Development readiness check</button>
      <JobDataControls
        api={api}
        device={device}
        connected={connected && actionsReady}
        job={job}
        support={support}
      />
    </>
  );
}
function methods({
  retention = testJobRetention,
  research = noResearch,
}: { retention?: RevenueJobRetention; research?: RevenueResearchStatus } = {}) {
  return {
    revenueCustomerRetention: vi.fn().mockResolvedValue(testRetentionPolicy),
    updateRevenueCustomerRetention: vi
      .fn()
      .mockResolvedValue({ ...testRetentionPolicy, revision: 1 }),
    revenueJobRetention: vi.fn().mockResolvedValue(retention),
    cleanupRevenueJobSource: vi.fn().mockResolvedValue(retention),
    revenueJobResearch: vi.fn().mockResolvedValue(research),
    requestRevenueJobResearch: vi.fn().mockResolvedValue(testResearch),
  } as unknown as WorkspaceApi;
}

describe('Revenue data controls', () => {
  it('updates future retention only after an explicit owner edit, using the displayed exact revision and digest', async () => {
    const api = methods();
    const { Wrapper } = harness();
    render(
      <CustomerRetentionControl
        api={api}
        device={deviceId}
        connected
        customer={testCustomer}
        done={vi.fn()}
      />,
      { wrapper: Wrapper }
    );
    const days = await screen.findByLabelText('Source retention for future proposals (days)');
    expect(api.updateRevenueCustomerRetention).not.toHaveBeenCalled();
    expect(
      screen.getByText(
        /Existing approved proposals and accepted jobs keep their exact frozen policy/
      )
    ).toBeVisible();
    fireEvent.change(days, { target: { value: '2' } });
    fireEvent.submit(days.closest('form')!);
    await waitFor(() => expect(api.updateRevenueCustomerRetention).toHaveBeenCalledOnce());
    expect(vi.mocked(api.updateRevenueCustomerRetention).mock.calls[0]).toEqual([
      testCustomer.id,
      'test',
      {
        requester_device_id: deviceId,
        idempotency_key: expect.any(String),
        source_retention_days: 2,
        expected_revision: 0,
        expected_policy_digest: testRetentionPolicy.policy_digest,
      },
    ]);
  });

  it('displays the immutable proposal policy and explicitly flags legacy reviews', () => {
    const frozen = { ...testRetentionPolicy, source_retention_days: 2, revision: 3 };
    const view = render(
      <RevenueReviewContent review={{ ...testProposal, source_retention_policy: frozen }} />
    );
    expect(screen.getByText('2 days from the first registered execution copy')).toBeVisible();
    expect(screen.getByText(`Policy SHA-256: ${frozen.policy_digest}`)).toBeVisible();
    expect(
      screen.getByText(/those retained text records may contain source excerpts/)
    ).toBeVisible();
    expect(screen.getByText(/Provider retention is outside local cleanup/)).toBeVisible();
    view.rerender(<RevenueReviewContent review={testProposal} />);
    expect(screen.getByText(/No valid frozen source-retention policy is present/)).toBeVisible();
  });

  it('refuses cleanup for an active job even if its form is manually submitted', async () => {
    const api = methods();
    const { Wrapper } = harness();
    render(<JobView api={api} />, { wrapper: Wrapper });
    const button = await screen.findByRole('button', { name: 'Request logical source cleanup' });
    expect(button).toBeDisabled();
    fireEvent.submit(button.closest('form')!);
    expect(api.cleanupRevenueJobSource).not.toHaveBeenCalled();
    expect(
      screen.getByText(/Finish or cancel this job before requesting source cleanup/)
    ).toBeVisible();
  });

  it('requires terminal-job confirmation, records exact cleanup intent, and keeps a pending receipt visibly pending', async () => {
    const api = methods();
    const { Wrapper } = harness();
    const pending: RevenueJobRetention = {
      ...testJobRetention,
      state: 'cleanup_pending',
      execution_allowed: false,
      blockers: ['worker_unreachable'],
    };
    vi.mocked(api.cleanupRevenueJobSource).mockImplementation(async () => {
      vi.mocked(api.revenueJobRetention).mockResolvedValue(pending);
      return pending;
    });
    render(<JobView api={api} job={{ ...testJob, status: 'cancelled' }} />, { wrapper: Wrapper });
    const button = await screen.findByRole('button', { name: 'Request logical source cleanup' });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.submit(button.closest('form')!);
    expect(api.cleanupRevenueJobSource).not.toHaveBeenCalled();
    expect(screen.getByText('Review and confirm the exact cleanup scope first.')).toBeVisible();
    fireEvent.click(screen.getByRole('checkbox', { name: /Remove only this terminal job/ }));
    fireEvent.submit(button.closest('form')!);
    await waitFor(() => expect(api.cleanupRevenueJobSource).toHaveBeenCalledOnce());
    expect(vi.mocked(api.cleanupRevenueJobSource).mock.calls[0]).toEqual([
      testJob.id,
      {
        requester_device_id: deviceId,
        expected_policy_digest: testRetentionPolicy.policy_digest,
        idempotency_key: expect.any(String),
      },
    ]);
    await screen.findByText(/Cleanup intent is recorded; removal is still pending/);
    expect(screen.queryByText(/were logically removed/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Development readiness check' })).toBeDisabled();
  });

  it('blocks development and research for a legacy job with no reviewed policy', async () => {
    const api = methods({
      retention: {
        ...testJobRetention,
        state: 'legacy_policy_review_required',
        policy: null,
        policy_digest: null,
        execution_allowed: false,
        blockers: ['legacy_policy_review_required'],
      },
    });
    const { Wrapper } = harness();
    render(<JobView api={api} />, { wrapper: Wrapper });
    await screen.findByRole('button', { name: 'Request bounded public research' });
    expect(screen.getByRole('button', { name: 'Development readiness check' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Request bounded public research' })).toBeDisabled();
  });

  it('disables cleanup and research while the main job detail or another job action is unresolved', async () => {
    const api = methods();
    const { Wrapper } = harness();
    const view = render(<JobView api={api} actionsReady={false} />, { wrapper: Wrapper });
    const research = await screen.findByRole('button', { name: 'Request bounded public research' });
    expect(research).toBeDisabled();
    fireEvent.submit(research.closest('form')!);
    expect(api.requestRevenueJobResearch).not.toHaveBeenCalled();
    view.rerender(
      <JobView api={api} actionsReady={false} job={{ ...testJob, status: 'cancelled' }} />
    );
    const cleanup = screen.getByRole('button', { name: 'Request logical source cleanup' });
    expect(cleanup).toBeDisabled();
    fireEvent.submit(cleanup.closest('form')!);
    expect(api.cleanupRevenueJobSource).not.toHaveBeenCalled();
  });

  it('starts research only from the owner form and binds the exact accepted proposal without customer source', async () => {
    const api = methods();
    const { Wrapper } = harness();
    render(<JobView api={api} />, { wrapper: Wrapper });
    const button = await screen.findByRole('button', { name: 'Request bounded public research' });
    await waitFor(() => expect(button).toBeEnabled());
    expect(api.requestRevenueJobResearch).not.toHaveBeenCalled();
    const question = screen.getByLabelText(/Public-source research question/);
    const repos = screen.getByLabelText(/Owner-selected public GitHub repositories/);
    fireEvent.change(question, { target: { value: 'Read https://github.com/example/reference' } });
    fireEvent.change(repos, { target: { value: testResearch.repositories.join('\n') } });
    fireEvent.submit(button.closest('form')!);
    expect(api.requestRevenueJobResearch).not.toHaveBeenCalled();
    fireEvent.change(question, { target: { value: testResearch.question } });
    fireEvent.change(repos, {
      target: { value: 'https://github.com/example/reference/tree/main' },
    });
    fireEvent.submit(button.closest('form')!);
    expect(api.requestRevenueJobResearch).not.toHaveBeenCalled();
    fireEvent.change(repos, { target: { value: testResearch.repositories.join('\n') } });
    fireEvent.submit(button.closest('form')!);
    await waitFor(() => expect(api.requestRevenueJobResearch).toHaveBeenCalledOnce());
    expect(vi.mocked(api.requestRevenueJobResearch).mock.calls[0]).toEqual([
      testJob.id,
      'test',
      {
        requester_device_id: deviceId,
        idempotency_key: expect.any(String),
        expected_proposal_digest: testJob.acceptance_evidence.accepted_payload_digest,
        question: testResearch.question,
        repositories: testResearch.repositories,
      },
    ]);
  });

  it('allows only exact retry after an uncertain research request, retaining the original scope and key', async () => {
    const api = methods();
    vi.mocked(api.requestRevenueJobResearch)
      .mockRejectedValueOnce(new WebApiError('connection'))
      .mockResolvedValueOnce(testResearch);
    const { Wrapper } = harness();
    render(<JobView api={api} />, { wrapper: Wrapper });
    const button = await screen.findByRole('button', { name: 'Request bounded public research' });
    await waitFor(() => expect(button).toBeEnabled());
    const question = screen.getByLabelText(/Public-source research question/);
    fireEvent.change(question, { target: { value: testResearch.question } });
    fireEvent.change(screen.getByLabelText(/Owner-selected public GitHub repositories/), {
      target: { value: testResearch.repositories[0] },
    });
    fireEvent.submit(button.closest('form')!);
    const retry = await screen.findByRole('button', { name: 'Retry same request' });
    expect(question).toBeDisabled();
    fireEvent.change(question, { target: { value: 'Changed after uncertain outcome' } });
    fireEvent.click(retry);
    await waitFor(() => expect(api.requestRevenueJobResearch).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.requestRevenueJobResearch).mock.calls[1]).toEqual(
      vi.mocked(api.requestRevenueJobResearch).mock.calls[0]
    );
  });

  it('blocks development for requested unsealed research and enables it only after a matching sealed refresh', async () => {
    const api = methods({ research: testResearch });
    const { Wrapper } = harness();
    render(<JobView api={api} />, { wrapper: Wrapper });
    await screen.findByText(testResearch.question);
    expect(screen.getByText(/Matching pinned source receipts establish provenance/)).toBeVisible();
    expect(screen.getByRole('link', { name: 'research_child' })).toHaveAttribute(
      'href',
      `#/tasks?task=${testResearch.children![0].task_id}`
    );
    expect(screen.getByRole('button', { name: 'Development readiness check' })).toBeDisabled();
    vi.mocked(api.revenueJobResearch).mockResolvedValue({
      ...testResearch,
      state: 'SEALED',
      packet_digest: 'e'.repeat(64),
      sealed_at: testJob.updated_at,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Check research status' }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Development readiness check' })).toBeEnabled()
    );
  });

  it.each([{ record_mode: 'live' as const }, { proposal_digest: 'f'.repeat(64) }])(
    'hides mismatched research and disables development: %j',
    async changed => {
      const api = methods({
        research: { ...testResearch, ...changed, state: 'SEALED', packet_digest: 'e'.repeat(64) },
      });
      const { Wrapper } = harness();
      render(<JobView api={api} />, { wrapper: Wrapper });
      await screen.findByText(/The research response does not match this exact accepted proposal/);
      expect(screen.queryByText(testResearch.question)).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Development readiness check' })).toBeDisabled();
    }
  );

  it('ignores research returned after the requester device changes', async () => {
    const other = 'f'.repeat(32);
    let finish!: (value: RevenueResearchStatus) => void;
    const api = methods();
    vi.mocked(api.revenueJobResearch).mockImplementation(async (_id, device) =>
      device === deviceId
        ? new Promise(resolve => {
            finish = resolve;
          })
        : noResearch
    );
    const { Wrapper } = harness();
    const view = render(<JobView api={api} />, { wrapper: Wrapper });
    await waitFor(() => expect(api.revenueJobResearch).toHaveBeenCalled());
    view.rerender(<JobView api={api} device={other} />);
    await screen.findByRole('button', { name: 'Request bounded public research' });
    await act(async () => finish(testResearch));
    expect(screen.queryByText(testResearch.question)).not.toBeInTheDocument();
    expect(screen.queryByText('Synthetic source-read progress')).not.toBeInTheDocument();
  });
});
