import { describe, expect, it } from 'vitest';
import { isTerminalTask } from './useTaskProgress';

describe('isTerminalTask', () => {
  it('treats rejection as a terminal result', () => {
    expect(isTerminalTask('REJECTED')).toBe(true);
  });

  it('keeps approval and execution states reconnectable', () => {
    expect(isTerminalTask('WAITING_APPROVAL')).toBe(false);
    expect(isTerminalTask('RUNNING')).toBe(false);
  });
});
