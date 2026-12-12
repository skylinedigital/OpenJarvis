import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  notifyUnauthorized,
  rememberComposerDraft,
  setHostedMode,
  stashUnsentDraft,
  takeUnsentDraft,
} from './hosted';

class MemoryStorage {
  private store = new Map<string, string>();
  getItem(key: string): string | null {
    return this.store.has(key) ? (this.store.get(key) as string) : null;
  }
  setItem(key: string, value: string): void {
    this.store.set(key, String(value));
  }
  removeItem(key: string): void {
    this.store.delete(key);
  }
}

describe('unsent drafts', () => {
  afterEach(() => {
    setHostedMode(false);
    vi.unstubAllGlobals();
  });

  it('keeps an unsent draft across a 401 redirect', () => {
    const storage = new MemoryStorage();
    const dispatchEvent = vi.fn();
    vi.stubGlobal('sessionStorage', storage);
    vi.stubGlobal('window', { dispatchEvent });
    rememberComposerDraft('draft that was not sent');
    setHostedMode(true);
    notifyUnauthorized();
    expect(dispatchEvent).toHaveBeenCalled();
    expect(takeUnsentDraft()).toBe('draft that was not sent');
    expect(takeUnsentDraft()).toBe('');
  });

  it('does not redirect when hosted mode is off', () => {
    const dispatchEvent = vi.fn();
    vi.stubGlobal('sessionStorage', new MemoryStorage());
    vi.stubGlobal('window', { dispatchEvent });
    rememberComposerDraft('local note');
    stashUnsentDraft();
    notifyUnauthorized();
    expect(dispatchEvent).not.toHaveBeenCalled();
    expect(takeUnsentDraft()).toBe('local note');
  });
});
