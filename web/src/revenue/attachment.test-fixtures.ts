/** Synthetic bytes and receipts used only by attachment tests. */
import { createHash } from 'node:crypto';
import type { RevenueImportedAttachment } from '../api/revenue';
import { customerId } from './revenue.test-fixtures';

export const attachmentText = 'Test-only proposal attachment.\n';
export const importedFile: RevenueImportedAttachment = {
  artifact_id: '7'.repeat(64),
  customer_id: customerId,
  record_mode: 'test',
  filename: 'brief.txt',
  sha256: createHash('sha256').update(attachmentText).digest('hex'),
  size_bytes: new TextEncoder().encode(attachmentText).length,
  status: 'available',
  created_at: '2026-12-05T04:00:00Z',
  expires_at: '2030-12-05T04:00:00Z',
};

export function attachmentResponse(text = attachmentText, overrides: Record<string, string> = {}) {
  return new Response(text, {
    headers: {
      'content-type': 'application/octet-stream',
      'content-disposition': `attachment; filename="${importedFile.filename}"`,
      'content-length': String(importedFile.size_bytes),
      'x-content-type-options': 'nosniff',
      'cache-control': 'no-store',
      ...overrides,
    },
  });
}
