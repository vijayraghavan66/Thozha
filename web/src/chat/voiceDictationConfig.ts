export const voiceDictationLimits = {
  maxDurationMs: 60_000,
  maxBytes: 24 * 1024 * 1024,
  timesliceMs: 1_000,
} as const;
