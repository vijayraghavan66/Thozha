import { useEffect, useRef, useState } from 'react';
import type { RevenueAttachment, RevenueImportedAttachment } from '../api/revenue';
import { revenueAttachmentLimits } from '../api/revenue';
import { field, formatDate, muted, outline } from '../components/styles';
import { Notice } from '../components/ui';
import { controlError } from '../pages/controlState';
import { prepareAttachmentFile } from './attachmentFiles';
import {
  attachmentIsAvailable,
  matchesImportedAttachment,
  useCustomerAttachments,
  type AttachmentScope,
  type ProposalAttachmentState,
} from './useProposalAttachments';
import { useRevenueWrite } from './useRevenueWrite';

function AttachmentUpload({
  state,
  disabled,
  completed,
}: {
  state: ProposalAttachmentState;
  disabled: boolean;
  completed: () => void;
}) {
  const [file, setFile] = useState<File>();
  const [hours, setHours] = useState('168');
  const [error, setError] = useState('');
  const [preparing, setPreparing] = useState(false);
  const preparingRef = useRef(false);
  const mounted = useRef(true);
  const reading = useRef<AbortController | undefined>(undefined);
  const save = useRevenueWrite(state.api.importRevenueAttachment, () => {
    if (mounted.current) completed();
  });
  const locked = preparing || save.isPending || save.uncertain;
  const markBusy = state.markBusy;
  useEffect(() => {
    markBusy(locked);
  }, [locked, markBusy]);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      reading.current?.abort();
      markBusy(false);
    };
  }, [markBusy]);
  useEffect(() => {
    if (!state.connected) reading.current?.abort();
  }, [state.connected]);

  async function upload() {
    if (!state.connected || disabled || preparingRef.current || locked || !file) return;
    const retention = Number(hours);
    if (
      !/^\d+$/.test(hours) ||
      !Number.isSafeInteger(retention) ||
      retention < 1 ||
      retention > 168
    ) {
      setError('Choose retention from 1 to 168 whole hours.');
      return;
    }
    preparingRef.current = true;
    markBusy(true);
    setPreparing(true);
    setError('');
    const controller = new AbortController();
    reading.current = controller;
    try {
      const prepared = await prepareAttachmentFile(file, controller.signal);
      if (!mounted.current || controller.signal.aborted) return;
      save.submit({
        requester_device_id: state.device,
        customer_id: state.customerId,
        record_mode: state.mode,
        ...prepared,
        retention_hours: retention,
      });
    } catch (failure) {
      if (mounted.current && !controller.signal.aborted) setError((failure as Error).message);
    } finally {
      preparingRef.current = false;
      if (mounted.current) setPreparing(false);
    }
  }

  return (
    <div className="space-y-3 rounded-xl border border-white/10 p-3">
      <label className="block text-xs">
        Choose a proposal attachment
        <input
          type="file"
          accept=".txt,.md,.pdf,text/plain,text/markdown,application/pdf"
          className={`${field} mt-2`}
          disabled={disabled || locked || !state.connected}
          onChange={event => {
            setFile(event.target.files?.[0]);
            setError('');
          }}
        />
      </label>
      <label className="block text-xs">
        Attachment retention (hours)
        <input
          className={`${field} mt-2`}
          type="number"
          min={1}
          max={168}
          step={1}
          value={hours}
          disabled={disabled || locked || !state.connected}
          onChange={event => setHours(event.target.value)}
        />
      </label>
      <button
        type="button"
        className={outline}
        onClick={() => void upload()}
        disabled={disabled || locked || !state.connected || !file}
      >
        {preparing
          ? 'Checking file…'
          : save.isPending
            ? 'Importing attachment…'
            : 'Import selected file'}
      </button>
      {error && <Notice error>{error}</Notice>}
      {save.isError && (
        <Notice error>
          {controlError(save.error, 'import the attachment')}
          {save.uncertain &&
            ' The outcome is unconfirmed. Retry only this exact saved file, scope, retention and request key.'}
        </Notice>
      )}
      {save.uncertain && (
        <button
          type="button"
          className={outline}
          onClick={save.retry}
          disabled={disabled || !state.connected || save.isPending}
        >
          Retry exact attachment import
        </button>
      )}
      <p className={muted}>
        TXT, MD or PDF · 1–32,768 bytes · 1–168 hours. Files are stored privately as download-only
        bytes; they are not parsed, executed or sent to a model. Importing does not attach a file to
        the proposal or send it to the customer.
      </p>
    </div>
  );
}

export function RevenueAttachmentDownload(
  props: AttachmentScope & { item: RevenueImportedAttachment; disabled?: boolean }
) {
  const { device, customerId, mode, item } = props;
  return (
    <AttachmentDownload
      key={`${device}:${customerId}:${mode}:${item.artifact_id}:${item.sha256}:${item.expires_at}`}
      {...props}
    />
  );
}

function AttachmentDownload({
  api,
  device,
  customerId,
  mode,
  connected,
  item,
  disabled = false,
}: AttachmentScope & { item: RevenueImportedAttachment; disabled?: boolean }) {
  const active = useRef<AbortController | undefined>(undefined);
  const mounted = useRef(true);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<{ error: boolean; text: string }>();
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      active.current?.abort();
    };
  }, []);
  useEffect(() => {
    if (!connected) active.current?.abort();
  }, [connected]);
  async function download() {
    if (
      disabled ||
      !connected ||
      active.current ||
      item.customer_id !== customerId ||
      item.record_mode !== mode ||
      !attachmentIsAvailable(item)
    )
      return;
    const controller = new AbortController();
    active.current = controller;
    setPending(true);
    setMessage(undefined);
    try {
      const bytes = await api.downloadRevenueAttachment(item, device, controller.signal);
      if (controller.signal.aborted || !mounted.current) return;
      const url = URL.createObjectURL(bytes);
      const link = document.createElement('a');
      link.download = item.filename;
      link.href = url;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 30_000);
      setMessage({ error: false, text: 'Exact file SHA-256 verified and sent to your downloads.' });
    } catch (failure) {
      if (!controller.signal.aborted && mounted.current)
        setMessage({
          error: true,
          text: `${controlError(failure, 'download the exact file')} No file was saved.`,
        });
    } finally {
      if (active.current === controller) {
        active.current = undefined;
        if (mounted.current) setPending(false);
      }
    }
  }
  return (
    <div className="space-y-2">
      <button
        type="button"
        className={outline}
        disabled={disabled || !connected || pending || !attachmentIsAvailable(item)}
        onClick={() => void download()}
      >
        {pending ? 'Verifying download…' : `Download ${item.filename}`}
      </button>
      {message && <Notice error={message.error}>{message.text}</Notice>}
    </div>
  );
}

export function ProposalAttachmentEditor({
  state,
  disabled,
}: {
  state: ProposalAttachmentState;
  disabled: boolean;
}) {
  const [uploadVersion, setUploadVersion] = useState(0);
  const [notice, setNotice] = useState('');
  return (
    <section aria-label="Proposal attachments" className="space-y-4">
      <h3 className="text-sm font-semibold">Proposal attachments</h3>
      <p className={muted}>
        Only files imported for this customer and record mode can be selected. At most 10 files per
        proposal, 20 active files per customer and 1 MiB per owner. Changing the selected files
        changes the review and requires a new approval.
      </p>
      <AttachmentUpload
        key={uploadVersion}
        state={state}
        disabled={disabled}
        completed={() => {
          state.imported();
          setUploadVersion(value => value + 1);
          setNotice('File imported. Select it below to include it in this proposal.');
        }}
      />
      {notice && (
        <p role="status" className={muted}>
          {notice}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <h4 className="text-xs font-semibold">Available customer files</h4>
        <button
          type="button"
          className={outline}
          disabled={!state.connected || state.list.isFetching || state.busy || disabled}
          onClick={() => void state.list.refetch()}
        >
          Refresh files
        </button>
      </div>
      {state.list.isPending && state.connected && (
        <p role="status" className={muted}>
          Loading this customer's files…
        </p>
      )}
      {state.list.isError && (
        <Notice error>{controlError(state.list.error, 'read the current customer files')}</Notice>
      )}
      {!state.records.length && !state.list.isPending && (
        <p className={muted}>No available files for this customer.</p>
      )}
      <ul className="space-y-3">
        {state.records.map(item => {
          const checked = state.selected.some(selected =>
            matchesImportedAttachment(item, selected)
          );
          const duplicateName = state.selected.some(
            selected =>
              selected.filename === item.filename && selected.artifact_id !== item.artifact_id
          );
          return (
            <li key={item.artifact_id} className="space-y-2 rounded-xl border border-white/10 p-3">
              <label className="flex items-start gap-3 text-xs">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={checked}
                  aria-label={`Attach ${item.filename} (${item.sha256.slice(0, 12)})`}
                  disabled={
                    disabled ||
                    state.busy ||
                    !state.current ||
                    !attachmentIsAvailable(item) ||
                    (!checked &&
                      (duplicateName ||
                        state.selected.length >= revenueAttachmentLimits.proposalFiles))
                  }
                  onChange={event =>
                    state.setSelected(selected =>
                      event.target.checked
                        ? [
                            ...selected,
                            {
                              filename: item.filename,
                              sha256: item.sha256,
                              artifact_id: item.artifact_id,
                            },
                          ]
                        : selected.filter(value => value.artifact_id !== item.artifact_id)
                    )
                  }
                />
                <span>
                  <b>{item.filename}</b> · {item.size_bytes} bytes
                  <br />
                  Expires {formatDate(item.expires_at)}
                </span>
              </label>
              <p className={`break-all ${muted}`}>SHA-256: {item.sha256}</p>
              <RevenueAttachmentDownload
                {...state}
                item={item}
                disabled={disabled || state.busy || !state.current}
              />
            </li>
          );
        })}
      </ul>
      <h4 className="text-xs font-semibold">
        Selected for this proposal: {state.selected.length}/10
      </h4>
      {!state.selected.length && (
        <p className={muted}>No files selected. Importing alone does not add an attachment.</p>
      )}
      <ul className="space-y-3">
        {state.selected.map((item, index) => {
          const available = state.records.some(
            record => matchesImportedAttachment(record, item) && attachmentIsAvailable(record)
          );
          return (
            <li
              key={item.artifact_id ?? `${item.filename}:${index}`}
              className="space-y-2 rounded-xl border border-white/10 p-3"
            >
              <p className="text-xs font-semibold">{item.filename}</p>
              <p className={`break-all ${muted}`}>{item.sha256}</p>
              {!available && (
                <Notice error>
                  Selected file is unavailable or expired. Refresh, remove it or import a
                  replacement before saving.
                </Notice>
              )}
              <button
                type="button"
                className={outline}
                disabled={disabled || state.busy}
                onClick={() =>
                  state.setSelected(selected =>
                    selected.filter((_, position) => position !== index)
                  )
                }
              >
                Remove {item.filename} from proposal
              </button>
            </li>
          );
        })}
      </ul>
      <p className={muted}>
        Removing a selection does not delete the stored file. Its recorded expiry still applies.
        File expiry does not erase business audit records, customer source workspaces or external
        copies.
      </p>
    </section>
  );
}

export function ProposalAttachmentDownloads(
  props: AttachmentScope & { attachments: RevenueAttachment[] }
) {
  return <ProposalDownloads key={`${props.device}:${props.customerId}:${props.mode}`} {...props} />;
}

function ProposalDownloads(props: AttachmentScope & { attachments: RevenueAttachment[] }) {
  const list = useCustomerAttachments(props);
  return (
    <section aria-label="Download reviewed proposal attachments" className="space-y-3">
      <h3 className="text-sm font-semibold">Download the exact reviewed files</h3>
      {list.isPending && props.connected && (
        <p role="status" className={muted}>
          Checking current attachment receipts…
        </p>
      )}
      {list.isError && (
        <Notice error>{controlError(list.error, 'check attachment availability')}</Notice>
      )}
      {props.attachments.map((descriptor, index) => {
        const item = list.data?.attachments.find(value =>
          matchesImportedAttachment(value, descriptor)
        );
        return (
          <div key={descriptor.artifact_id ?? index} className="space-y-2">
            {item ? (
              <>
                <p className={muted}>
                  {item.filename} · Expires {formatDate(item.expires_at)}
                </p>
                <RevenueAttachmentDownload
                  {...props}
                  item={item}
                  disabled={list.isFetching || list.isError}
                />
              </>
            ) : (
              !list.isPending && (
                <Notice error>
                  {descriptor.filename} is unavailable, expired or does not match this review. No
                  substitute file will be downloaded.
                </Notice>
              )
            )}
          </div>
        );
      })}
    </section>
  );
}
