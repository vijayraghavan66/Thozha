import { webcrypto } from 'node:crypto';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { WebApiError, type WorkspaceApi } from '../api/client';
import type { RevenueImportedAttachment } from '../api/revenue';
import { ProposalForm } from './RevenueForms';
import { RevenueAttachmentDownload } from './ProposalAttachments';
import { RevenueReviewContent } from './RevenueReviewContent';
import { prepareAttachmentFile } from './attachmentFiles';
import { attachmentText, importedFile } from './attachment.test-fixtures';
import { customerId, deviceId, testOpportunity, testProposal } from './revenue.test-fixtures';

beforeEach(() => vi.stubGlobal('crypto', webcrypto));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function harness() {
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={cache}>{children}</QueryClientProvider>
  );
  return { cache, Wrapper };
}
function form(api: WorkspaceApi, device = deviceId, current = testProposal) {
  return (
    <ProposalForm
      api={api}
      device={device}
      connected
      done={vi.fn()}
      opportunity={testOpportunity}
      current={current}
    />
  );
}
function methods(initial: RevenueImportedAttachment[] = []) {
  const records = [...initial];
  const api = {
    revenueCustomerAttachments: vi
      .fn()
      .mockImplementation(async (_customer, device) => ({
        attachments: device === deviceId ? [...records] : [],
      })),
    importRevenueAttachment: vi.fn().mockImplementation(async () => {
      records.push(importedFile);
      return importedFile;
    }),
    reviseRevenueProposal: vi.fn().mockResolvedValue(testProposal),
  } as unknown as WorkspaceApi;
  return api;
}

describe('Proposal attachment controls', () => {
  it('imports only on request, requires explicit selection, and includes exact immutable descriptors in the revision', async () => {
    const api = methods();
    const { Wrapper } = harness();
    render(form(api), { wrapper: Wrapper });
    await screen.findByText('No available files for this customer.');
    fireEvent.change(screen.getByLabelText('Choose a proposal attachment'), {
      target: { files: [new File([attachmentText], importedFile.filename)] },
    });
    expect(api.importRevenueAttachment).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Import selected file' }));
    fireEvent.click(screen.getByRole('button', { name: /Checking file|Import selected file/ }));
    const checkbox = await screen.findByRole('checkbox', { name: /^Attach brief.txt/ });
    expect(api.importRevenueAttachment).toHaveBeenCalledOnce();
    expect(vi.mocked(api.importRevenueAttachment).mock.calls[0][0]).toMatchObject({
      requester_device_id: deviceId,
      customer_id: customerId,
      record_mode: 'test',
      filename: importedFile.filename,
      sha256: importedFile.sha256,
      content_base64: btoa(attachmentText),
      retention_hours: 168,
    });
    expect(checkbox).not.toBeChecked();
    await waitFor(() => expect(checkbox).toBeEnabled());
    fireEvent.click(checkbox);
    fireEvent.submit(screen.getByRole('button', { name: 'Save new revision' }).closest('form')!);
    await waitFor(() => expect(api.reviseRevenueProposal).toHaveBeenCalledOnce());
    expect(vi.mocked(api.reviseRevenueProposal).mock.calls[0][1]).toMatchObject({
      expected_revision: testProposal.revision,
      expected_payload_digest: testProposal.payload_digest,
      proposal: {
        attachments: [
          {
            filename: importedFile.filename,
            sha256: importedFile.sha256,
            artifact_id: importedFile.artifact_id,
          },
        ],
      },
    });
    expect(vi.mocked(api.reviseRevenueProposal).mock.calls[0][1].proposal).not.toHaveProperty(
      'content_base64'
    );
  });

  it('removes the proposal selection without claiming to delete the stored bytes', async () => {
    const api = methods([importedFile]);
    const { Wrapper } = harness();
    const selected = {
      filename: importedFile.filename,
      sha256: importedFile.sha256,
      artifact_id: importedFile.artifact_id,
    };
    render(form(api, deviceId, { ...testProposal, attachments: [selected] }), { wrapper: Wrapper });
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: /^Attach brief.txt/ })).toBeChecked()
    );
    fireEvent.click(screen.getByRole('button', { name: 'Remove brief.txt from proposal' }));
    expect(screen.getByText(/Removing a selection does not delete the stored file/)).toBeVisible();
    fireEvent.submit(screen.getByRole('button', { name: 'Save new revision' }).closest('form')!);
    await waitFor(() => expect(api.reviseRevenueProposal).toHaveBeenCalledOnce());
    expect(vi.mocked(api.reviseRevenueProposal).mock.calls[0][1].proposal.attachments).toEqual([]);
  });

  it('retries an uncertain upload with only the captured original bytes, retention and key', async () => {
    const api = methods();
    vi.mocked(api.importRevenueAttachment).mockRejectedValueOnce(new WebApiError('connection'));
    const { Wrapper } = harness();
    render(form(api), { wrapper: Wrapper });
    fireEvent.change(screen.getByLabelText('Choose a proposal attachment'), {
      target: { files: [new File([attachmentText], importedFile.filename)] },
    });
    fireEvent.change(screen.getByLabelText('Attachment retention (hours)'), {
      target: { value: '6' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Import selected file' }));
    const retry = await screen.findByRole('button', { name: 'Retry exact attachment import' });
    expect(screen.getByLabelText('Choose a proposal attachment')).toBeDisabled();
    expect(screen.getByLabelText('Attachment retention (hours)')).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Save new revision' })).toBeDisabled();
    fireEvent.click(retry);
    await waitFor(() => expect(api.importRevenueAttachment).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.importRevenueAttachment).mock.calls[1][0]).toEqual(
      vi.mocked(api.importRevenueAttachment).mock.calls[0][0]
    );
    expect(vi.mocked(api.importRevenueAttachment).mock.calls[1][0].retention_hours).toBe(6);
  });

  it('refuses a selected file that expires before save even when its earlier list was valid', async () => {
    const api = methods([importedFile]);
    const { Wrapper } = harness();
    render(form(api, deviceId, { ...testProposal, attachments: [importedFile] }), {
      wrapper: Wrapper,
    });
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: /^Attach brief.txt/ })).toBeEnabled()
    );
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse(importedFile.expires_at) + 1);
    fireEvent.submit(screen.getByRole('button', { name: 'Save new revision' }).closest('form')!);
    expect(
      await screen.findByText(
        'A selected attachment is unavailable, expired or changed. Remove it or import and select a new file.'
      )
    ).toBeVisible();
    expect(api.reviseRevenueProposal).not.toHaveBeenCalled();
  });

  it('drops the old view when the selected device changes while import is pending', async () => {
    const api = methods();
    let finish!: (value: RevenueImportedAttachment) => void;
    vi.mocked(api.importRevenueAttachment).mockImplementation(
      () =>
        new Promise(resolve => {
          finish = resolve;
        })
    );
    const { Wrapper } = harness();
    const view = render(form(api), { wrapper: Wrapper });
    fireEvent.change(screen.getByLabelText('Choose a proposal attachment'), {
      target: { files: [new File([attachmentText], importedFile.filename)] },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Import selected file' }));
    await waitFor(() => expect(api.importRevenueAttachment).toHaveBeenCalledOnce());
    view.rerender(form(api, 'f'.repeat(32)));
    await act(async () => finish(importedFile));
    expect(
      screen.queryByText('File imported. Select it below to include it in this proposal.')
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: /^Attach brief.txt/ })).not.toBeInTheDocument();
    expect(vi.mocked(api.importRevenueAttachment).mock.calls[0][0].requester_device_id).toBe(
      deviceId
    );
  });

  it.each([
    ['script.html', 'data'],
    ['empty.txt', ''],
    ['large.pdf', 'x'.repeat(32769)],
  ])('rejects unsupported local file %s before import', async (name, contents) => {
    await expect(
      prepareAttachmentFile(new File([contents], name), new AbortController().signal)
    ).rejects.toThrow();
  });

  it('aborts a pending binary download on owner change and discards a late successful body', async () => {
    let finish!: (value: Blob) => void;
    let signal!: AbortSignal;
    const api = {
      downloadRevenueAttachment: vi.fn().mockImplementation((_item, _device, value) => {
        signal = value;
        return new Promise(resolve => {
          finish = resolve;
        });
      }),
    } as unknown as WorkspaceApi;
    const create = vi.fn();
    vi.stubGlobal(
      'URL',
      class extends URL {
        static createObjectURL = create;
        static revokeObjectURL = vi.fn();
      }
    );
    const props = {
      api,
      device: deviceId,
      customerId,
      mode: 'test' as const,
      connected: true,
      item: importedFile,
    };
    const view = render(<RevenueAttachmentDownload {...props} />);
    fireEvent.click(screen.getByRole('button', { name: 'Download brief.txt' }));
    expect(api.downloadRevenueAttachment).toHaveBeenCalledOnce();
    view.rerender(<RevenueAttachmentDownload {...props} device={'f'.repeat(32)} />);
    expect(signal.aborted).toBe(true);
    await act(async () => finish(new Blob([attachmentText], { type: 'application/octet-stream' })));
    expect(create).not.toHaveBeenCalled();
    expect(screen.queryByText(/Exact file SHA-256 verified/)).not.toBeInTheDocument();
  });

  it('makes delivery archive expiry visible in the full review', () => {
    render(<RevenueReviewContent review={{ artifact_expires_at: '2020-01-01T00:00:00Z' }} />);
    expect(screen.getByText('Delivery archive expiry')).toBeVisible();
    expect(
      screen.getByText(/Expired; a fresh verified archive and review are required/)
    ).toBeVisible();
  });
});
