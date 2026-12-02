import type { SupervisorCancellation } from '../api/control';
import { Notice } from '../components/ui';

export function CancellationStatus({ result }: { result: SupervisorCancellation }) {
  return (
    <Notice>
      {result.cancelled
        ? 'Supervisor cancellation recorded.'
        : `Task is ${result.state.toLowerCase()} and was not cancelled.`}
      <span className="mt-2 block">
        Workspace cleanup: {result.cleanup_pending ? 'pending' : 'no cleanup pending'}.
      </span>
      <span className="block">
        Model process cancellation:{' '}
        {result.model_process_cancel_pending ? 'pending' : 'no cancellation pending'}.
      </span>
      <span className="block">
        Development capabilities revoked: {result.development_capabilities_revoked}.
      </span>
      {result.summary && <span className="mt-1 block">{result.summary}</span>}
      {result.action_may_have_started &&
        ' An approved action may already have started and cannot be undone here.'}
    </Notice>
  );
}
