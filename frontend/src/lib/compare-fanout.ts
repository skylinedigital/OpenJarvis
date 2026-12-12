export interface CompareTarget {
  id: string;
  model: string;
  ready: boolean;
}

export interface PaneResult {
  id: string;
  status: 'done' | 'error' | 'stopped' | 'skipped';
  content: string;
  error?: string;
}

export function estimateTokens(text: string): number {
  const trimmed = text.trim();
  if (!trimmed) return 0;
  return Math.max(1, Math.ceil(trimmed.length / 4));
}

export function deltaFromSseData(data: string): string {
  try {
    const parsed = JSON.parse(data) as {
      choices?: Array<{ delta?: { content?: string } }>;
      content?: string;
    };
    const delta = parsed.choices?.[0]?.delta?.content;
    if (typeof delta === 'string') return delta;
    if (typeof parsed.content === 'string') return parsed.content;
  } catch {
    return '';
  }
  return '';
}

function aborted(signal: AbortSignal, err: unknown): boolean {
  if (signal.aborted) return true;
  return err instanceof DOMException && err.name === 'AbortError';
}

/**
 * Run one stream per target. A throw or abort in one pane does not cancel
 * the others: each target gets its own AbortController.
 */
export async function runCompareFanout(
  targets: CompareTarget[],
  run: (target: CompareTarget, signal: AbortSignal) => Promise<string>,
  controllers: Map<string, AbortController>,
): Promise<PaneResult[]> {
  return Promise.all(targets.map(async (target): Promise<PaneResult> => {
    if (!target.ready || !target.model) {
      return {
        id: target.id,
        status: 'skipped',
        content: '',
        error: 'Provider is not ready',
      };
    }
    const controller = new AbortController();
    controllers.set(target.id, controller);
    try {
      const content = await run(target, controller.signal);
      if (controller.signal.aborted) {
        return { id: target.id, status: 'stopped', content };
      }
      return { id: target.id, status: 'done', content };
    } catch (err) {
      if (aborted(controller.signal, err)) {
        return { id: target.id, status: 'stopped', content: '' };
      }
      return {
        id: target.id,
        status: 'error',
        content: '',
        error: err instanceof Error ? err.message : 'Request failed',
      };
    } finally {
      if (controllers.get(target.id) === controller) controllers.delete(target.id);
    }
  }));
}
