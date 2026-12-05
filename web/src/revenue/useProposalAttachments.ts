import { useCallback, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import type { WorkspaceApi } from '../api/client';
import type { RevenueAttachment, RevenueImportedAttachment, RevenueMode } from '../api/revenue';
import { revenueAttachmentLimits } from '../api/revenue';

export type AttachmentScope = {
  api: WorkspaceApi;
  device: string;
  customerId: string;
  mode: RevenueMode;
  connected: boolean;
};

export function matchesImportedAttachment(
  item: RevenueImportedAttachment,
  descriptor: RevenueAttachment
) {
  return (
    item.artifact_id === descriptor.artifact_id &&
    item.filename === descriptor.filename &&
    item.sha256 === descriptor.sha256
  );
}

export function attachmentIsAvailable(item: RevenueImportedAttachment) {
  return item.status === 'available' && Date.parse(item.expires_at) > Date.now();
}

export function useCustomerAttachments({
  api,
  device,
  customerId,
  mode,
  connected,
}: AttachmentScope) {
  return useQuery({
    queryKey: ['revenue', device, 'customer-attachments', customerId, mode],
    queryFn: ({ signal }) => api.revenueCustomerAttachments(customerId, device, mode, signal),
    enabled: connected,
    retry: false,
    staleTime: 0,
    refetchInterval: connected ? 30_000 : false,
  });
}

export function useProposalAttachments(scope: AttachmentScope, initial: RevenueAttachment[]) {
  const cache = useQueryClient();
  const list = useCustomerAttachments(scope);
  const [selected, setSelected] = useState(initial);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const markBusy = useCallback((value: boolean) => {
    busyRef.current = value;
    setBusy(value);
  }, []);
  const records = list.data?.attachments ?? [];
  const current = scope.connected && !list.isPending && !list.isFetching && !list.isError;
  function checkedSelection(): RevenueAttachment[] {
    if (busyRef.current)
      throw new Error('Finish or reconcile the pending attachment import first.');
    if (!selected.length) return [];
    if (!current)
      throw new Error('Refresh the current customer attachments before saving this proposal.');
    if (
      selected.length > revenueAttachmentLimits.proposalFiles ||
      new Set(selected.map(item => item.filename)).size !== selected.length ||
      selected.some(
        item =>
          !records.some(
            record =>
              matchesImportedAttachment(record, item) &&
              record.customer_id === scope.customerId &&
              record.record_mode === scope.mode &&
              attachmentIsAvailable(record)
          )
      )
    )
      throw new Error(
        'A selected attachment is unavailable, expired or changed. Remove it or import and select a new file.'
      );
    return selected.map(item => ({
      filename: item.filename,
      sha256: item.sha256,
      artifact_id: item.artifact_id,
    }));
  }
  return {
    ...scope,
    list,
    selected,
    setSelected,
    records,
    current,
    busy,
    markBusy,
    checkedSelection,
    imported: () => {
      void cache.invalidateQueries({
        queryKey: ['revenue', scope.device, 'customer-attachments', scope.customerId, scope.mode],
      });
    },
  };
}

export type ProposalAttachmentState = ReturnType<typeof useProposalAttachments>;
