import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { fetchCloudProviders, branchThread, type CloudProviderInfo } from '../../lib/api';
import {
  deltaFromSseData,
  estimateTokens,
  runCompareFanout,
  type CompareTarget,
} from '../../lib/compare-fanout';
import { rememberComposerDraft, takeUnsentDraft } from '../../lib/hosted';
import { streamChat } from '../../lib/sse';
import { generateId, useAppStore } from '../../lib/store';
import { serverThreadToConversation, syncConversation } from '../../lib/threads-sync';

type ProviderId = 'openai' | 'anthropic' | 'google';

interface PaneState {
  id: ProviderId;
  label: string;
  model: string;
  ready: boolean;
  models: string[];
  status: 'idle' | 'streaming' | 'done' | 'error' | 'stopped' | 'skipped';
  content: string;
  error?: string;
  latencyMs?: number;
  tokens?: number;
  prompt: string;
}

const ORDER: ProviderId[] = ['openai', 'anthropic', 'google'];
const LABELS: Record<ProviderId, string> = {
  openai: 'GPT',
  anthropic: 'Claude',
  google: 'Gemini',
};

function emptyPanes(): PaneState[] {
  return ORDER.map((id) => ({
    id,
    label: LABELS[id],
    model: '',
    ready: false,
    models: [],
    status: 'idle',
    content: '',
    prompt: '',
  }));
}

export function CompareBoard() {
  const [panes, setPanes] = useState<PaneState[]>(emptyPanes);
  const [input, setInput] = useState('');
  const [active, setActive] = useState<ProviderId>('openai');
  const controllers = useRef(new Map<string, AbortController>());
  const temperature = useAppStore((s) => s.settings.temperature);
  const maxTokens = useAppStore((s) => s.settings.maxTokens);

  useEffect(() => {
    const draft = takeUnsentDraft();
    if (draft) setInput(draft);
  }, []);

  useEffect(() => {
    rememberComposerDraft(input);
  }, [input]);

  useEffect(() => {
    let cancelled = false;
    fetchCloudProviders()
      .then((providers) => {
        if (cancelled) return;
        setPanes((current) => current.map((pane) => {
          const match = providers.find((provider) => provider.id === pane.id);
          return applyProvider(pane, match);
        }));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  function patch(id: string, partial: Partial<PaneState>) {
    setPanes((current) => current.map((pane) => (
      pane.id === id ? { ...pane, ...partial } : pane
    )));
  }

  async function runPanes(targets: PaneState[], prompt: string) {
    const history = useAppStore.getState().messages.map((message) => ({
      role: message.role,
      content: message.content,
    }));
    const messages = [...history, { role: 'user', content: prompt }];
    const started = performance.now();
    await runCompareFanout(
      targets.map((pane): CompareTarget => ({
        id: pane.id,
        model: pane.model,
        ready: pane.ready,
      })),
      async (target, signal) => {
        let text = '';
        patch(target.id, { status: 'streaming', content: '', error: undefined, prompt, latencyMs: undefined, tokens: undefined });
        for await (const event of streamChat({
          model: target.model,
          messages,
          stream: true,
          temperature,
          max_tokens: maxTokens,
        }, signal)) {
          text += deltaFromSseData(event.data);
          patch(target.id, { content: text });
        }
        patch(target.id, {
          content: text,
          latencyMs: Math.round(performance.now() - started),
          tokens: estimateTokens(text),
        });
        return text;
      },
      controllers.current,
    ).then((results) => {
      setPanes((current) => current.map((pane) => {
        const result = results.find((item) => item.id === pane.id);
        if (!result || pane.prompt !== prompt) return pane;
        return { ...pane, status: result.status, error: result.error };
      }));
    });
  }

  async function send() {
    const prompt = input.trim();
    if (!prompt || panes.some((pane) => pane.status === 'streaming')) return;
    setInput('');
    setPanes((current) => current.map((pane) => ({
      ...pane,
      prompt,
      content: '',
      error: pane.ready ? undefined : 'API key not configured',
      status: pane.ready && pane.model ? 'streaming' : 'skipped',
      latencyMs: undefined,
      tokens: undefined,
    })));
    const snapshot = panes.map((pane) => ({ ...pane, prompt }));
    await runPanes(snapshot, prompt);
  }

  async function retry(pane: PaneState) {
    if (!pane.prompt) return;
    patch(pane.id, { status: 'streaming', content: '', error: undefined });
    await runPanes([pane], pane.prompt);
  }

  function stop(id: string) {
    controllers.current.get(id)?.abort();
  }

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      toast.success('Copied');
    } catch {
      toast.error('Could not copy');
    }
  }

  async function continueWith(pane: PaneState) {
    if (!pane.content || !pane.prompt) return;
    const store = useAppStore.getState();
    const convId = store.activeId ?? store.createConversation(pane.model);
    const userId = generateId();
    store.addMessage(convId, {
      id: userId,
      role: 'user',
      content: pane.prompt,
      timestamp: Date.now(),
    });
    try {
      await syncConversation(convId);
      const branched = await branchThread(convId, {
        message_id: userId,
        message: { role: 'assistant', content: pane.content, model: pane.model },
      });
      store.adoptServerThread(serverThreadToConversation(branched));
    } catch {
      store.addMessage(convId, {
        id: generateId(),
        role: 'assistant',
        content: pane.content,
        timestamp: Date.now(),
      });
      toast.error('Saved locally. The server branch did not complete.');
    }
    store.setSelectedModel(pane.model);
    store.setCompareMode(false);
  }

  const streaming = panes.some((pane) => pane.status === 'streaming');

  return (
    <div className="flex flex-col h-full w-full min-h-0 min-w-0">
      <div className="flex-1 min-h-0 p-2">
        <div className="hidden min-[1024px]:grid grid-cols-3 gap-2 h-full min-h-0">
          {panes.map((pane) => (
            <PaneCard
              key={pane.id}
              pane={pane}
              onModel={(model) => patch(pane.id, { model })}
              onStop={() => stop(pane.id)}
              onRetry={() => { void retry(pane); }}
              onCopy={() => { void copy(pane.content); }}
              onContinue={() => { void continueWith(pane); }}
            />
          ))}
        </div>
        <div className="min-[1024px]:hidden flex flex-col h-full min-h-0">
          <div className="flex shrink-0" role="tablist" aria-label="Models">
            {panes.map((pane) => (
              <button
                key={pane.id}
                type="button"
                role="tab"
                aria-selected={active === pane.id}
                className="min-h-11 flex-1 text-sm cursor-pointer"
                style={{
                  color: active === pane.id ? 'var(--color-accent)' : 'var(--color-text-secondary)',
                  borderBottom: active === pane.id ? '2px solid var(--color-accent)' : '2px solid transparent',
                  background: 'transparent',
                }}
                onClick={() => setActive(pane.id)}
              >
                {pane.label}
                {pane.status === 'streaming' && (
                  <span
                    className="inline-block w-2 h-2 ml-1 rounded-full align-middle animate-pulse"
                    style={{ background: 'var(--color-accent)' }}
                    aria-label="streaming"
                  />
                )}
              </button>
            ))}
          </div>
          <div className="flex-1 min-h-0 pt-2">
            {panes.filter((pane) => pane.id === active).map((pane) => (
              <PaneCard
                key={pane.id}
                pane={pane}
                onModel={(model) => patch(pane.id, { model })}
                onStop={() => stop(pane.id)}
                onRetry={() => { void retry(pane); }}
                onCopy={() => { void copy(pane.content); }}
                onContinue={() => { void continueWith(pane); }}
              />
            ))}
          </div>
        </div>
      </div>
      <form
        className="sticky bottom-0 z-10 px-3 pt-2"
        style={{
          paddingBottom: 'max(0.75rem, env(safe-area-inset-bottom))',
          background: 'var(--color-bg)',
        }}
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        <div
          className="flex items-end gap-2 rounded-2xl px-3 py-2"
          style={{ border: '1px solid var(--color-border)', background: 'var(--color-surface)' }}
        >
          <textarea
            value={input}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault();
                void send();
              }
            }}
            rows={1}
            placeholder="Ask GPT, Claude, and Gemini…"
            className="flex-1 min-h-11 resize-none bg-transparent outline-none text-sm py-2"
            style={{ color: 'var(--color-text)' }}
          />
          <button
            type="submit"
            disabled={streaming || !input.trim()}
            className="min-h-11 min-w-11 px-3 rounded-xl text-sm cursor-pointer disabled:opacity-40"
            style={{ background: 'var(--color-accent)', color: 'white', border: 'none' }}
          >
            Send
          </button>
        </div>
      </form>
    </div>
  );
}

function applyProvider(pane: PaneState, match: CloudProviderInfo | undefined): PaneState {
  if (!match) return pane;
  const model = match.models.includes(pane.model) ? pane.model : (match.models[0] ?? '');
  return { ...pane, label: match.label || pane.label, ready: match.ready, models: match.models, model };
}

function PaneCard({
  pane,
  onModel,
  onStop,
  onRetry,
  onCopy,
  onContinue,
}: {
  pane: PaneState;
  onModel: (model: string) => void;
  onStop: () => void;
  onRetry: () => void;
  onCopy: () => void;
  onContinue: () => void;
}) {
  const badge = pane.status === 'done' || pane.status === 'stopped'
    ? [
        pane.latencyMs != null ? `${(pane.latencyMs / 1000).toFixed(1)}s` : null,
        pane.tokens ? `~${pane.tokens} tok` : null,
      ].filter(Boolean).join(' · ')
    : '';

  return (
    <section
      className="flex flex-col h-full min-h-0 rounded-xl overflow-hidden"
      style={{ border: '1px solid var(--color-border)', background: 'var(--color-surface)' }}
    >
      <header
        className="flex items-center gap-2 px-3 py-2 shrink-0"
        style={{ borderBottom: '1px solid var(--color-border)' }}
      >
        <span
          className="inline-block w-2 h-2 rounded-full shrink-0"
          style={{ background: pane.ready ? 'var(--color-success)' : 'var(--color-warning)' }}
        />
        <span className="text-sm font-medium" style={{ color: 'var(--color-text)' }}>{pane.label}</span>
        <select
          aria-label={`${pane.label} model`}
          value={pane.model}
          onChange={(event) => onModel(event.target.value)}
          className="min-h-11 ml-auto max-w-[55%] text-xs rounded-lg px-2"
          style={{
            background: 'var(--color-bg-secondary)',
            color: 'var(--color-text)',
            border: '1px solid var(--color-border)',
          }}
        >
          {pane.models.map((model) => (
            <option key={model} value={model}>{model}</option>
          ))}
        </select>
      </header>
      <div className="flex-1 min-h-0 overflow-y-auto px-3 py-2 text-sm whitespace-pre-wrap break-words" style={{ color: 'var(--color-text)' }}>
        {pane.content || (
          <span style={{ color: 'var(--color-text-tertiary)' }}>
            {pane.error || (pane.status === 'streaming' ? 'Streaming…' : 'Waiting for a prompt')}
          </span>
        )}
      </div>
      <footer className="flex flex-wrap items-center gap-1 px-2 py-2 shrink-0" style={{ borderTop: '1px solid var(--color-border)' }}>
        {badge && (
          <span className="text-[11px] px-2" style={{ color: 'var(--color-text-tertiary)' }}>{badge}</span>
        )}
        {pane.status === 'streaming' && (
          <button type="button" className="min-h-11 px-3 text-xs rounded-lg cursor-pointer" onClick={onStop}>Stop</button>
        )}
        {pane.prompt && pane.status !== 'streaming' && (
          <button type="button" className="min-h-11 px-3 text-xs rounded-lg cursor-pointer" onClick={onRetry}>Retry</button>
        )}
        {pane.content && (
          <button type="button" className="min-h-11 px-3 text-xs rounded-lg cursor-pointer" onClick={onCopy}>Copy</button>
        )}
        {pane.content && pane.status !== 'streaming' && (
          <button
            type="button"
            className="min-h-11 px-3 text-xs rounded-lg cursor-pointer"
            style={{ background: 'var(--color-accent)', color: 'white', border: 'none' }}
            onClick={onContinue}
          >
            Continue with this answer
          </button>
        )}
      </footer>
    </section>
  );
}
