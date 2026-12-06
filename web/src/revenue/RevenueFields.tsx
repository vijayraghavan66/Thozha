import type { ReactNode } from 'react';
import { field, muted, outline, solid } from '../components/styles';
import { Notice } from '../components/ui';
import { controlError } from '../pages/controlState';
import type { RevenueMode } from '../api/revenue';

export function Field({
  label,
  name,
  value,
  type = 'text',
  required = true,
  hint,
  min,
  max,
  step,
}: {
  label: string;
  name: string;
  value?: string | number;
  type?: string;
  required?: boolean;
  hint?: string;
  min?: number;
  max?: number;
  step?: string;
}) {
  return (
    <label className="block text-xs">
      {label}
      <input
        className={`${field} mt-2`}
        name={name}
        defaultValue={value}
        type={type}
        required={required}
        min={min}
        max={max}
        step={step}
        maxLength={240}
      />
      {hint && <span className={muted}>{hint}</span>}
    </label>
  );
}

export function TextField({
  label,
  name,
  value,
  required = true,
  hint,
  rows = 3,
}: {
  label: string;
  name: string;
  value?: string;
  required?: boolean;
  hint?: string;
  rows?: number;
}) {
  return (
    <label className="block text-xs">
      {label}
      <textarea
        className={`${field} mt-2`}
        name={name}
        defaultValue={value}
        required={required}
        rows={rows}
        maxLength={4000}
      />
      {hint && <span className={muted}>{hint}</span>}
    </label>
  );
}

export function Check({
  name,
  children,
  required = true,
  checked = false,
}: {
  name: string;
  children: ReactNode;
  required?: boolean;
  checked?: boolean;
}) {
  return (
    <label className="flex items-start gap-3 text-xs leading-5">
      <input
        name={name}
        type="checkbox"
        required={required}
        defaultChecked={checked}
        className="mt-1 h-4 w-4 shrink-0"
      />
      <span>{children}</span>
    </label>
  );
}

export function ModeField({ value = 'test' }: { value?: RevenueMode }) {
  return (
    <label className="block text-xs">
      Record mode
      <select name="record_mode" className={`${field} mt-2`} defaultValue={value}>
        <option value="test">Test record — excluded from actual income</option>
        <option value="live">Live customer record</option>
      </select>
    </label>
  );
}

export function FormActions({
  pending,
  uncertain,
  error,
  localError,
  retry,
  label,
  connected,
}: {
  pending: boolean;
  uncertain: boolean;
  error: unknown;
  localError?: string;
  retry: () => void;
  label: string;
  connected: boolean;
}) {
  return (
    <div className="mt-5 space-y-3">
      {localError && <Notice error>{localError}</Notice>}
      {error != null && (
        <Notice error>
          {controlError(error, label.toLowerCase())}
          {uncertain &&
            ' The result is unconfirmed. Refresh the workspace before continuing; retrying sends only the same saved request.'}
        </Notice>
      )}
      {uncertain ? (
        <button type="button" className={outline} onClick={retry} disabled={!connected || pending}>
          Retry same request
        </button>
      ) : (
        <button type="submit" className={solid} disabled={!connected || pending}>
          {pending ? 'Saving…' : label}
        </button>
      )}
    </div>
  );
}

export function Detail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] font-semibold text-[#b8b9c2]">{label}</dt>
      <dd className="mt-1 whitespace-pre-wrap break-words text-xs leading-6 text-[#eeeff2]">
        {children}
      </dd>
    </div>
  );
}

export function TextList({ items, empty = 'None recorded.' }: { items: string[]; empty?: string }) {
  return items.length ? (
    <ul className="list-disc space-y-1 pl-4">
      {items.map((item, index) => (
        <li key={index}>{item}</li>
      ))}
    </ul>
  ) : (
    <span className={muted}>{empty}</span>
  );
}
