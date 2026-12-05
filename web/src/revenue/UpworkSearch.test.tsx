import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { WebApiError, type WorkspaceApi } from '../api/client';
import { UpworkSearch } from './UpworkSearch';
import { deviceId } from './revenue.test-fixtures';

describe('Owner-directed provider search', () => {
  it('does not search on mount, typing, reconnect or result display; results are temporary and unranked', async () => {
    const user = userEvent.setup();
    const searchRevenueUpwork = vi.fn().mockResolvedValue({
      source_attribution: 'Upwork official GraphQL API',
      retrieved_at: '2026-12-05T04:00:00Z',
      search_expression: 'explicit criteria',
      items: [
        {
          id: 'official-reference',
          title: 'Provider source fixture',
          description: '<script>Never execute source text</script>',
          amount: { displayValue: '45', currency: 'USD' },
        },
      ],
    });
    const api = { searchRevenueUpwork } as unknown as WorkspaceApi;
    const view = render(<UpworkSearch api={api} device={deviceId} connected />);
    expect(searchRevenueUpwork).not.toHaveBeenCalled();
    await user.type(screen.getByLabelText('Your Upwork search expression'), 'explicit criteria');
    expect(searchRevenueUpwork).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Run my Upwork search' }));
    await screen.findByText('Provider source fixture');
    expect(searchRevenueUpwork).toHaveBeenCalledOnce();
    expect(searchRevenueUpwork.mock.calls[0][0]).toMatchObject({
      requester_device_id: deviceId,
      owner_directed: true,
      search_expression: 'explicit criteria',
    });
    expect(screen.getByText('<script>Never execute source text</script>')).toBeVisible();
    expect(
      screen.queryByRole('button', { name: /import|rank|save opportunity/i })
    ).not.toBeInTheDocument();
    view.rerender(<UpworkSearch api={api} device={deviceId} connected={false} />);
    view.rerender(<UpworkSearch api={api} device={deviceId} connected />);
    expect(searchRevenueUpwork).toHaveBeenCalledOnce();
    await user.click(screen.getByRole('button', { name: 'Clear search results' }));
    expect(screen.queryByText('Provider source fixture')).not.toBeInTheDocument();
    expect(searchRevenueUpwork).toHaveBeenCalledOnce();
  });

  it('does not auto-retry unavailable profiles and rejects oversized UTF-8 criteria locally', async () => {
    const searchRevenueUpwork = vi.fn().mockRejectedValue(new WebApiError('http', 503));
    render(
      <UpworkSearch
        api={{ searchRevenueUpwork } as unknown as WorkspaceApi}
        device={deviceId}
        connected
      />
    );
    const input = screen.getByLabelText('Your Upwork search expression');
    fireEvent.change(input, { target: { value: 'தமிழ்'.repeat(80) } });
    fireEvent.submit(screen.getByRole('form', { name: 'Search Upwork' }));
    expect(await screen.findByText(/at most 512 UTF-8 bytes/)).toBeVisible();
    expect(searchRevenueUpwork).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: 'my criteria' } });
    fireEvent.submit(screen.getByRole('form', { name: 'Search Upwork' }));
    await screen.findByText(/Upwork search is unavailable/);
    expect(searchRevenueUpwork).toHaveBeenCalledOnce();
  });

  it('aborts the in-flight request on leaving the owner-scoped view', async () => {
    const searchRevenueUpwork = vi.fn().mockImplementation(() => new Promise(() => {}));
    const view = render(
      <UpworkSearch
        api={{ searchRevenueUpwork } as unknown as WorkspaceApi}
        device={deviceId}
        connected
      />
    );
    fireEvent.change(screen.getByLabelText('Your Upwork search expression'), {
      target: { value: 'my criteria' },
    });
    fireEvent.submit(screen.getByRole('form', { name: 'Search Upwork' }));
    await waitFor(() => expect(searchRevenueUpwork).toHaveBeenCalledOnce());
    const signal: AbortSignal = searchRevenueUpwork.mock.calls[0][1];
    view.unmount();
    expect(signal.aborted).toBe(true);
  });
});
