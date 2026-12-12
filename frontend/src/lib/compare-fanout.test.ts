import { describe, expect, it } from 'vitest';
import { deltaFromSseData, estimateTokens, runCompareFanout } from './compare-fanout';

describe('runCompareFanout', () => {
  it('keeps the other panes running when one provider fails', async () => {
    const results = await runCompareFanout(
      [
        { id: 'openai', model: 'gpt-4o', ready: true },
        { id: 'anthropic', model: 'claude', ready: true },
        { id: 'google', model: 'gemini', ready: true },
      ],
      async (target) => {
        if (target.id === 'anthropic') throw new Error('claude down');
        return `${target.id} ok`;
      },
      new Map(),
    );
    const byId = Object.fromEntries(results.map((result) => [result.id, result]));
    expect(byId.openai).toMatchObject({ status: 'done', content: 'openai ok' });
    expect(byId.google).toMatchObject({ status: 'done', content: 'google ok' });
    expect(byId.anthropic.status).toBe('error');
    expect(byId.anthropic.error).toBe('claude down');
  });

  it('stops only the aborted pane', async () => {
    const controllers = new Map<string, AbortController>();
    const results = await runCompareFanout(
      [
        { id: 'openai', model: 'gpt', ready: true },
        { id: 'google', model: 'gemini', ready: true },
      ],
      async (target, signal) => {
        if (target.id === 'openai') {
          controllers.get('openai')?.abort();
          if (signal.aborted) throw new DOMException('aborted', 'AbortError');
        }
        return 'kept';
      },
      controllers,
    );
    expect(results.find((result) => result.id === 'openai')?.status).toBe('stopped');
    expect(results.find((result) => result.id === 'google')).toMatchObject({
      status: 'done',
      content: 'kept',
    });
  });

  it('skips a provider that is not ready', async () => {
    const results = await runCompareFanout(
      [{ id: 'google', model: '', ready: false }],
      async () => 'nope',
      new Map(),
    );
    expect(results[0]?.status).toBe('skipped');
  });
});

describe('stream helpers', () => {
  it('reads a chat completion delta', () => {
    const raw = JSON.stringify({ choices: [{ delta: { content: 'Hi' } }] });
    expect(deltaFromSseData(raw)).toBe('Hi');
    expect(deltaFromSseData('not-json')).toBe('');
  });

  it('estimates tokens from text length', () => {
    expect(estimateTokens('')).toBe(0);
    expect(estimateTokens('abcd')).toBe(1);
    expect(estimateTokens('abcdefgh')).toBe(2);
  });
});
