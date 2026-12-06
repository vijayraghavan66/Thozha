import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { WebApiError } from '../api/client';
import type { RevenueWrite } from '../api/revenue';
import { useRevenueWrite } from './useRevenueWrite';
import { deviceId } from './revenue.test-fixtures';

describe('Revenue mutation uncertainty', () => {
  it('blocks double taps and replays only the immutable original body and key after a lost response', async () => {
    let rejectFirst!: (error: Error) => void;
    const execute = vi
      .fn<
        (body: RevenueWrite & { amount_minor: number; lines: string[] }) => Promise<{ id: string }>
      >()
      .mockImplementationOnce(
        () =>
          new Promise((_resolve, reject) => {
            rejectFirst = reject;
          })
      )
      .mockResolvedValueOnce({ id: 'saved' });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useRevenueWrite(execute, vi.fn()), { wrapper });
    const input = { requester_device_id: deviceId, amount_minor: 200000, lines: ['exact scope'] };
    act(() => {
      result.current.submit(input);
      result.current.submit(input);
    });
    await waitFor(() => expect(execute).toHaveBeenCalledTimes(1));
    input.lines[0] = 'changed later';
    act(() => rejectFirst(new WebApiError('connection')));
    await waitFor(() => expect(result.current.uncertain).toBe(true));
    act(() => result.current.submit({ ...input, amount_minor: 999999 }));
    expect(execute).toHaveBeenCalledTimes(1);
    act(() => result.current.retry());
    await waitFor(() => expect(execute).toHaveBeenCalledTimes(2));
    expect(execute.mock.calls[1][0]).toEqual(execute.mock.calls[0][0]);
    expect(execute.mock.calls[1][0]).toMatchObject({
      amount_minor: 200000,
      lines: ['exact scope'],
    });
  });
});
