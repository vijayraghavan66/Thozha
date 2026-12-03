import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { WebApiError, type WorkspaceApi } from '../api/client';
import AutomationStudio from './AutomationStudio';

describe('AutomationStudio local draft fallback', () => {
  it.each(['html', 'protocol'] as const)(
    'keeps drafts explicitly local when capabilities return a %s error',
    async kind => {
      const api = {
        automationCapabilities: vi.fn().mockRejectedValue(new WebApiError(kind)),
        createAutomation: vi.fn(),
        updateAutomation: vi.fn(),
        actOnAutomation: vi.fn(),
      } as unknown as WorkspaceApi;
      const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
      });
      const user = userEvent.setup();

      render(
        <QueryClientProvider client={queryClient}>
          <AutomationStudio api={api} connected />
        </QueryClientProvider>
      );

      await user.click(await screen.findByRole('button', { name: /New draft/ }));
      expect(screen.getByText('Create an unscheduled draft')).toBeInTheDocument();
      await user.type(screen.getByLabelText('Routine name'), 'Local-only plan');
      await user.click(screen.getByRole('button', { name: 'Keep draft on this page' }));

      expect(screen.getByText('Local-only plan')).toBeInTheDocument();
      expect(screen.getByText('LOCAL DRAFT')).toBeInTheDocument();
      expect(
        screen.getByText(/not saved, scheduled, enabled or run on your host/)
      ).toBeInTheDocument();
      expect(api.createAutomation).not.toHaveBeenCalled();
      expect(api.updateAutomation).not.toHaveBeenCalled();
      expect(api.actOnAutomation).not.toHaveBeenCalled();
    }
  );
});
