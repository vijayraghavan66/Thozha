import { useRef } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { mayHaveBeenAccepted } from '../api/client';
import type { RevenueWrite } from '../api/revenue';

/** Ambiguous writes can only replay the same captured payload and key. */
export function useRevenueWrite<Input extends RevenueWrite, Result>(
  execute: (body: Input) => Promise<Result>,
  completed: (result: Result) => void
) {
  const inFlight = useRef(false);
  const cache = useQueryClient();
  const mutation = useMutation({
    mutationKey: ['revenue-write'],
    mutationFn: execute,
    retry: false,
    onSuccess: completed,
    onSettled: (_result, _error, input) => {
      inFlight.current = false;
      void cache.invalidateQueries({ queryKey: ['revenue', input.requester_device_id] });
    },
  });
  const uncertain = mutation.isError && mayHaveBeenAccepted(mutation.error);
  function submit(body: Omit<Input, 'idempotency_key'>) {
    if (inFlight.current || mutation.isSuccess || uncertain) return;
    inFlight.current = true;
    const captured = structuredClone({ ...body, idempotency_key: crypto.randomUUID() }) as Input;
    mutation.mutate(captured);
  }
  function retry() {
    if (!uncertain || !mutation.variables || inFlight.current) return;
    inFlight.current = true;
    mutation.mutate(mutation.variables);
  }
  return { ...mutation, submit, retry, uncertain };
}
