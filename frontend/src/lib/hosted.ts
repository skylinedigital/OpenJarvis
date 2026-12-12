import { useEffect, useState } from 'react';

let hosted = false;
const listeners = new Set<() => void>();

const COMPOSER_DRAFT = 'oj-composer-draft';
const UNSENT_DRAFT = 'oj-unsent-draft';

export function isHostedMode(): boolean {
  return hosted;
}

export function setHostedMode(on: boolean): void {
  if (hosted === on) return;
  hosted = on;
  listeners.forEach((listener) => listener());
}

export function subscribeHosted(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useHostedMode(): boolean {
  const [on, setOn] = useState(isHostedMode);
  useEffect(() => subscribeHosted(() => setOn(isHostedMode())), []);
  return on;
}

export function rememberComposerDraft(text: string): void {
  try {
    if (text) sessionStorage.setItem(COMPOSER_DRAFT, text);
    else sessionStorage.removeItem(COMPOSER_DRAFT);
  } catch {
    // Private browsing can reject storage writes.
  }
}

export function stashUnsentDraft(): void {
  try {
    const text = sessionStorage.getItem(COMPOSER_DRAFT) || '';
    if (text.trim()) sessionStorage.setItem(UNSENT_DRAFT, text);
  } catch {
    // Keep the in-memory composer if storage is unavailable.
  }
}

export function takeUnsentDraft(): string {
  try {
    const text = sessionStorage.getItem(UNSENT_DRAFT) || '';
    sessionStorage.removeItem(UNSENT_DRAFT);
    return text;
  } catch {
    return '';
  }
}

export function notifyUnauthorized(): void {
  if (!hosted) return;
  stashUnsentDraft();
  window.dispatchEvent(new CustomEvent('oj-unauthorized'));
}
