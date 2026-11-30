const AUTOSAVE_DEBOUNCE_MS = 1200;
// Dispatch edits immediately in the final five seconds; this is not server grace.
const EXPIRY_SAVE_WINDOW_MS = 5000;

export function autosaveDelayMs(deadlineMs: number | null, serverNowMs: number): number {
  return deadlineMs === null
    ? AUTOSAVE_DEBOUNCE_MS
    : Math.max(0, Math.min(AUTOSAVE_DEBOUNCE_MS, deadlineMs - serverNowMs - EXPIRY_SAVE_WINDOW_MS));
}

/** Serialize full-response writes and acknowledge only the revision actually sent. */
export class AttemptAutosave<T> {
  private value: T;
  private revision = 0;
  private savedRevision = 0;
  private running: Promise<void> | null = null;

  constructor(initial: T) {
    this.value = initial;
  }

  get pending(): boolean {
    return this.savedRevision !== this.revision;
  }

  update(value: T): void {
    this.value = value;
    this.revision += 1;
  }

  flush(send: (value: T) => Promise<void>): Promise<void> {
    if (this.running) return this.running;
    if (!this.pending) return Promise.resolve();
    const drain = async (): Promise<void> => {
      while (this.pending) {
        const revision = this.revision;
        await send(this.value);
        this.savedRevision = revision;
      }
    };
    this.running = drain().finally(() => { this.running = null; });
    return this.running;
  }
}
