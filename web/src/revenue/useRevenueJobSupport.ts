import { useQuery } from '@tanstack/react-query';
import type { WorkspaceApi } from '../api/client';
import type { RevenueJob } from '../api/revenue';

export function revenueJobIsTerminal(status: string) {
  return ['completed', 'cancelled', 'delivered', 'failed', 'rejected'].includes(
    status.toLowerCase()
  );
}

export function useRevenueJobSupport(
  api: WorkspaceApi,
  device: string,
  id: string,
  connected: boolean
) {
  const retention = useQuery({
    queryKey: ['revenue', device, 'job-retention', id],
    queryFn: ({ signal }) => api.revenueJobRetention(id, device, signal),
    enabled: connected,
    retry: false,
    staleTime: 0,
    refetchInterval: connected ? 15_000 : false,
  });
  const research = useQuery({
    queryKey: ['revenue', device, 'job-research', id],
    queryFn: ({ signal }) => api.revenueJobResearch(id, device, signal),
    enabled: connected,
    retry: false,
    staleTime: 0,
    refetchInterval: connected ? 15_000 : false,
  });
  function retentionCurrent(job: RevenueJob) {
    return (
      connected &&
      !retention.isFetching &&
      !retention.isError &&
      !!retention.data &&
      retention.data.job_id === job.id &&
      retention.data.customer_id === job.customer_id &&
      retention.data.record_mode === job.record_mode
    );
  }
  function researchCurrent(job: RevenueJob) {
    return (
      connected &&
      !research.isFetching &&
      !research.isError &&
      !!research.data &&
      (!research.data.requested ||
        (research.data.job_id === job.id &&
          research.data.record_mode === job.record_mode &&
          research.data.proposal_digest === job.acceptance_evidence.accepted_payload_digest))
    );
  }
  function executionAllowed(job: RevenueJob) {
    return (
      retentionCurrent(job) &&
      retention.data!.execution_allowed &&
      researchCurrent(job) &&
      (!research.data!.requested ||
        (research.data!.state === 'SEALED' && !!research.data!.packet_digest))
    );
  }
  return { retention, research, retentionCurrent, researchCurrent, executionAllowed };
}

export type RevenueJobSupport = ReturnType<typeof useRevenueJobSupport>;
