import { useEffect, useRef, useState } from 'react';
import { WebApiError, type WorkspaceApi } from '../api/client';
import type { RevenueUpworkSearch } from '../api/revenue';
import { field, formatDate, muted, outline, solid } from '../components/styles';
import { Notice, Panel } from '../components/ui';
import { controlError } from '../pages/controlState';

/** Provider content stays in this mounted, owner-scoped view; it never enters the record cache. */
export function UpworkSearch({
  api,
  device,
  connected,
}: {
  api: WorkspaceApi;
  device: string;
  connected: boolean;
}) {
  const [expression, setExpression] = useState('');
  const [result, setResult] = useState<RevenueUpworkSearch>();
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const active = useRef<AbortController | undefined>(undefined);
  useEffect(() => () => active.current?.abort(), []);

  async function search() {
    if (!connected || active.current) return;
    if (
      !expression.trim() ||
      new TextEncoder().encode(expression).length > 512 ||
      Array.from(expression).some(char => char.charCodeAt(0) < 32)
    ) {
      setError(
        'Enter your search criteria using at most 512 UTF-8 bytes and no control characters.'
      );
      return;
    }
    const controller = new AbortController();
    active.current = controller;
    setPending(true);
    setResult(undefined);
    setError('');
    try {
      const response = await api.searchRevenueUpwork(
        {
          requester_device_id: device,
          idempotency_key: crypto.randomUUID(),
          search_expression: expression,
          owner_directed: true,
        },
        controller.signal
      );
      if (!controller.signal.aborted) setResult(response);
    } catch (failure) {
      if (!controller.signal.aborted)
        setError(
          failure instanceof WebApiError && failure.status === 503
            ? 'Upwork search is unavailable. The authorized provider profile may need configuration or attention; retry later. No results were saved.'
            : controlError(failure, 'search Upwork')
        );
    } finally {
      if (!controller.signal.aborted) {
        active.current = undefined;
        setPending(false);
      }
    }
  }

  return (
    <Panel cls="p-5 sm:p-6">
      <section aria-label="Owner-directed Upwork search" className="space-y-4">
        <h2 className="text-sm font-semibold">Search Upwork</h2>
        <p className={muted}>
          Enter your own criteria and run one search through the official Upwork API. Up to five
          results are shown, newest first. A host profile with approved API access is required.
        </p>
        <form
          aria-label="Search Upwork"
          className="space-y-3"
          onSubmit={event => {
            event.preventDefault();
            void search();
          }}
        >
          <label className="block text-xs">
            Your Upwork search expression
            <input
              className={`${field} mt-2`}
              value={expression}
              required
              maxLength={512}
              onChange={event => setExpression(event.target.value)}
              disabled={pending}
              autoComplete="off"
              spellCheck={false}
            />
          </label>
          <button
            className={solid}
            type="submit"
            disabled={!connected || pending || !expression.trim()}
          >
            {pending ? 'Searching Upwork…' : 'Run my Upwork search'}
          </button>
        </form>
        <p className={muted}>
          Search results are temporary source material for your review. They are not saved, ranked
          by Thozha, copied into opportunities, or sent to a model. Leaving this section clears
          them.
        </p>
        {error && <Notice error>{error}</Notice>}
        {result && (
          <div className="space-y-4" aria-live="polite">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className={muted}>
                {result.source_attribution} · Retrieved {formatDate(result.retrieved_at)} · Newest
                first
              </p>
              <button type="button" className={outline} onClick={() => setResult(undefined)}>
                Clear search results
              </button>
            </div>
            <p className="break-words text-xs">Criteria: {result.search_expression}</p>
            {!result.items.length && <p className={muted}>No matching results were returned.</p>}
            {result.items.map((item, index) => (
              <article
                key={`${item.id}-${index}`}
                className="space-y-3 rounded-xl border border-white/10 p-4"
              >
                <h3 className="break-words text-sm font-semibold">{item.title}</h3>
                <p className={muted}>Upwork reference: {item.id}</p>
                {item.amount && (
                  <p className="text-xs">
                    Listed amount: {item.amount.displayValue} {item.amount.currency}
                  </p>
                )}
                <p className="whitespace-pre-wrap break-words text-xs leading-6">
                  {item.description ?? 'No description returned.'}
                </p>
              </article>
            ))}
          </div>
        )}
      </section>
    </Panel>
  );
}
