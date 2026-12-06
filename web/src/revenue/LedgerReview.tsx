import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { WorkspaceApi } from '../api/client';
import type { RevenueLedgerEntry } from '../api/revenue';
import { formatDate } from '../components/styles';
import { Chip, Loading, Notice } from '../components/ui';
import { controlError } from '../pages/controlState';
import { Check, Detail, Field, FormActions } from './RevenueFields';
import { humanState, money } from './format';
import { useRevenueWrite } from './useRevenueWrite';

type Props = {
  api: WorkspaceApi;
  device: string;
  connected: boolean;
  id: string;
  done: () => void;
};

export function LedgerReview({ api, device, connected, id, done }: Props) {
  const detail = useQuery({
    queryKey: ['revenue', device, 'ledger', id],
    queryFn: ({ signal }) => api.revenueLedgerEntry(id, device, signal),
    enabled: connected,
    retry: false,
    staleTime: 0,
  });
  return (
    <div className="space-y-4">
      {detail.isPending && connected && <Loading label="Loading the exact financial entry…" />}
      {detail.isError && (
        <Notice error retry={connected ? () => void detail.refetch() : undefined}>
          {controlError(detail.error, 'read the financial entry')} Confirmation is disabled until
          the current entry is available.
        </Notice>
      )}
      {detail.data && (
        <LedgerEvidenceForm
          key={`${detail.data.id}:${detail.data.revision}:${detail.data.payload_digest}`}
          api={api}
          device={device}
          connected={connected && !detail.isFetching && !detail.isError}
          entry={detail.data}
          done={done}
        />
      )}
    </div>
  );
}

function LedgerEvidenceForm({
  api,
  device,
  connected,
  entry,
  done,
}: Omit<Props, 'id'> & { entry: RevenueLedgerEntry }) {
  const [error, setError] = useState('');
  const save = useRevenueWrite(
    (body: Parameters<WorkspaceApi['confirmRevenueLedgerEntry']>[1]) =>
      api.confirmRevenueLedgerEntry(entry.id, body),
    done
  );
  const canConfirm = connected && entry.status === 'unverified';
  return (
    <div className="space-y-4">
      <Chip>{entry.record_mode === 'test' ? 'TEST · EXCLUDED FROM ACTUALS' : 'LIVE'}</Chip>
      <dl className="grid gap-4 sm:grid-cols-2">
        <Detail label="Recorded amount">{money(entry.amount_minor, entry.currency)}</Detail>
        <Detail label="Record type">{humanState(entry.kind)}</Detail>
        <Detail label="Exact related job">{entry.job_id ?? 'No related job'}</Detail>
        <Detail label="Occurred at">{formatDate(entry.occurred_at)}</Detail>
        <Detail label="Current revision">{entry.revision}</Detail>
        <Detail label="Entry SHA-256">{entry.payload_digest}</Detail>
      </dl>
      {entry.note && <p className="whitespace-pre-wrap text-xs">{entry.note}</p>}
      {entry.status === 'confirmed' ? (
        <Notice>
          This entry already has owner-verified evidence. No new confirmation is needed.
        </Notice>
      ) : (
        <form
          onSubmit={event => {
            event.preventDefault();
            setError('');
            if (!canConfirm) return;
            const data = new FormData(event.currentTarget);
            const reference = String(data.get('reference') ?? '').trim();
            const sha = String(data.get('sha256') ?? '').trim();
            if (!reference || !/^[0-9a-f]{64}$/.test(sha) || data.get('verified') !== 'on') {
              setError(
                'Provide the source reference, a lowercase SHA-256, and your explicit evidence acknowledgment.'
              );
              return;
            }
            save.submit({
              requester_device_id: device,
              expected_revision: entry.revision,
              expected_payload_digest: entry.payload_digest,
              evidence_reference: reference,
              evidence_sha256: sha,
              owner_verified: true,
            });
          }}
        >
          <fieldset
            className="space-y-4"
            disabled={!canConfirm || save.isPending || save.uncertain}
          >
            <Notice>
              Confirming updates this exact entry. Its amount, type, job, and date stay as shown; it
              does not create another payment or move funds.
            </Notice>
            <Field
              label="Source evidence reference"
              name="reference"
              value={entry.evidence_reference}
            />
            <Field
              label="Source evidence SHA-256"
              name="sha256"
              value={entry.evidence_sha256 ?? ''}
            />
            <Check name="verified">
              I checked this exact amount and record against the source evidence. This is my
              verification, not an independently fetched provider or bank confirmation.
            </Check>
          </fieldset>
          <FormActions
            {...save}
            pending={save.isPending}
            connected={canConfirm}
            localError={error}
            label="Confirm this entry's evidence"
          />
        </form>
      )}
    </div>
  );
}
