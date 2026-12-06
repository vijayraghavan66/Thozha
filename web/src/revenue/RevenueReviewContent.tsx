import { Detail, TextList } from './RevenueFields';
import { formatDate, muted } from '../components/styles';
import { money } from './format';
import { RetentionPolicyReview } from './RevenueDataControls';

export function RevenueReviewContent({ review }: { review: Record<string, unknown> }) {
  const string = (key: string) => (typeof review[key] === 'string' ? (review[key] as string) : '');
  const list = (key: string) =>
    Array.isArray(review[key])
      ? (review[key] as unknown[]).filter((item): item is string => typeof item === 'string')
      : [];
  const amount = (key: string) =>
    typeof review[key] === 'number' && Number.isSafeInteger(review[key])
      ? money(review[key] as number, 'INR')
      : 'Not recorded';
  const attachmentRows = Array.isArray(review.attachments)
    ? (review.attachments as Record<string, unknown>[])
    : [];
  const milestoneRows = Array.isArray(review.milestones)
    ? (review.milestones as Record<string, unknown>[])
    : [];
  return (
    <div className="space-y-5">
      <dl className="grid min-w-0 gap-4 sm:grid-cols-2">
        <Detail label="Exact recipient">{string('recipient')}</Detail>
        {string('customer_id') && (
          <Detail label="Customer reference">{string('customer_id')}</Detail>
        )}
        {string('job_reference') && (
          <Detail label="Job reference">{string('job_reference')}</Detail>
        )}
        {typeof review.amount_minor === 'number' && (
          <Detail label="Price">{amount('amount_minor')}</Detail>
        )}
        {string('deadline_at') && (
          <Detail label="Delivery deadline">{formatDate(string('deadline_at'))}</Detail>
        )}
        <div className="sm:col-span-2">
          <Detail label="Exact work scope">{string('scope')}</Detail>
        </div>
        {Array.isArray(review.deliverables) && (
          <Detail label="Deliverables">
            <TextList items={list('deliverables')} />
          </Detail>
        )}
        {Array.isArray(review.acceptance_criteria) && (
          <Detail label="Acceptance criteria">
            <TextList items={list('acceptance_criteria')} />
          </Detail>
        )}
        {typeof review.expected_test_count === 'number' && (
          <Detail label="Required test discovery">
            {String(review.expected_test_count)} tests
          </Detail>
        )}
        {typeof review.application_cost_minor === 'number' && (
          <Detail label="Application cost">{amount('application_cost_minor')}</Detail>
        )}
        {typeof review.estimated_expenses_minor === 'number' && (
          <Detail label="Estimated expenses">{amount('estimated_expenses_minor')}</Detail>
        )}
        {typeof review.expense_budget_minor === 'number' && (
          <Detail label="Expense limit">{amount('expense_budget_minor')}</Detail>
        )}
        {Array.isArray(review.milestones) && (
          <Detail label="Milestones">
            {milestoneRows.length ? (
              <ul className="space-y-1">
                {milestoneRows.map((item, index) => (
                  <li key={index}>
                    {String(item.name)} · {money(Number(item.amount_minor), 'INR')}
                  </li>
                ))}
              </ul>
            ) : (
              'None recorded.'
            )}
          </Detail>
        )}
        {Array.isArray(review.assumptions) && (
          <Detail label="Assumptions">
            <TextList items={list('assumptions')} />
          </Detail>
        )}
        {Array.isArray(review.exclusions) && (
          <Detail label="Exclusions">
            <TextList items={list('exclusions')} />
          </Detail>
        )}
        {Array.isArray(review.limitations) && (
          <Detail label="Known limitations">
            <TextList items={list('limitations')} />
          </Detail>
        )}
        {string('input_revision') && (
          <Detail label="Input revision">
            <span className="break-all">{string('input_revision')}</span>
          </Detail>
        )}
        {string('candidate_digest') && (
          <Detail label="Verified candidate SHA-256">
            <span className="break-all">{string('candidate_digest')}</span>
          </Detail>
        )}
        {string('artifact_expires_at') && (
          <Detail label="Delivery archive expiry">
            {formatDate(string('artifact_expires_at'))}
            {Date.parse(string('artifact_expires_at')) <= Date.now() &&
              ' · Expired; a fresh verified archive and review are required.'}
          </Detail>
        )}
        <div className="sm:col-span-2">
          <Detail label="Complete outgoing message">
            <div className="rounded-xl border border-white/10 bg-black/15 p-4">
              {string('outgoing_message')}
            </div>
          </Detail>
        </div>
        <div className="sm:col-span-2">
          <Detail label="Attachments and exact SHA-256">
            {attachmentRows.length ? (
              <ul className="space-y-3">
                {attachmentRows.map((item, index) => (
                  <li key={index} className="rounded-xl border border-white/10 p-3">
                    <b>{String(item.filename)}</b>
                    <p className="break-all">{String(item.sha256)}</p>
                    {item.artifact_id != null && (
                      <p className={muted}>Artifact: {String(item.artifact_id)}</p>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              'No attachments.'
            )}
          </Detail>
        </div>
      </dl>
      {('source_retention_policy' in review || 'opportunity_id' in review) && (
        <RetentionPolicyReview value={review.source_retention_policy} />
      )}
      {review.verification != null && (
        <details>
          <summary className="cursor-pointer text-xs font-semibold">
            Independent verification evidence
          </summary>
          <pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-black/20 p-4 text-xs">
            {JSON.stringify(review.verification, null, 2)}
          </pre>
        </details>
      )}
      <details>
        <summary className="cursor-pointer text-xs text-[#b8b9c2]">Complete review payload</summary>
        <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-black/20 p-4 text-xs">
          {JSON.stringify(review, null, 2)}
        </pre>
      </details>
    </div>
  );
}
