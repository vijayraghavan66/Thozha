export const childTaskPollIntervalMs = 5_000;

const terminalChildStates = new Set(['COMPLETED', 'FAILED', 'REJECTED', 'CANCELLED']);

export function childTaskPollInterval(children?: readonly { state: string }[]) {
  return children?.some(child => !terminalChildStates.has(child.state))
    ? childTaskPollIntervalMs
    : false;
}
