import { revenueAttachmentLimits } from '../api/revenue';

/** Read only an explicitly selected local file. Imported bytes are never previewed or parsed. */
export async function prepareAttachmentFile(file: File, signal: AbortSignal) {
  if (!/^[A-Za-z0-9][A-Za-z0-9_. -]*\.(?:txt|md|pdf)$/i.test(file.name) || file.name.length > 160)
    throw new Error(
      'Choose a TXT, MD or PDF file with a simple filename of at most 160 characters.'
    );
  if (file.size < 1 || file.size > revenueAttachmentLimits.bytes)
    throw new Error('Each attachment must contain 1–32,768 bytes (32 KiB).');
  if (!globalThis.crypto?.subtle)
    throw new Error('A secure browser context with SHA-256 support is required to import files.');
  signal.throwIfAborted();
  const buffer = await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    const abort = () => reader.abort();
    const clear = () => signal.removeEventListener('abort', abort);
    reader.onload = () => {
      clear();
      if (reader.result instanceof ArrayBuffer) resolve(reader.result);
      else reject(new Error('The selected file could not be read.'));
    };
    reader.onerror = () => {
      clear();
      reject(new Error('The selected file could not be read.'));
    };
    reader.onabort = () => {
      clear();
      reject(new DOMException('File read cancelled', 'AbortError'));
    };
    signal.addEventListener('abort', abort, { once: true });
    reader.readAsArrayBuffer(file);
  });
  signal.throwIfAborted();
  if (buffer.byteLength !== file.size)
    throw new Error('The selected file changed while being read.');
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', buffer));
  signal.throwIfAborted();
  let binary = '';
  for (const byte of new Uint8Array(buffer)) binary += String.fromCharCode(byte);
  return {
    filename: file.name,
    sha256: Array.from(hash, byte => byte.toString(16).padStart(2, '0')).join(''),
    content_base64: btoa(binary),
  };
}
