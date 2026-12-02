import { describe, expect, it } from 'vitest';
import { taskListState } from './taskFilterState';

describe('Supervisor task filter query state', () => {
  it('queries terminal failure and rejection from completed history', () => {
    expect(taskListState('failed')).toBe('completed');
    expect(taskListState('rejected')).toBe('completed');
    expect(taskListState('completed')).toBe('completed');
  });

  it('queries active and approval-waiting tasks from active history', () => {
    expect(taskListState('active')).toBe('active');
    expect(taskListState('waiting-approval')).toBe('active');
  });

  it('preserves the all-history query', () => {
    expect(taskListState('all')).toBe('all');
  });
});
