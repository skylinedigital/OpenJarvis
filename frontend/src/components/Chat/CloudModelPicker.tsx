import { useEffect, useState } from 'react';
import { fetchCloudProviders, type CloudProviderInfo } from '../../lib/api';
import { useHostedMode } from '../../lib/hosted';
import { useAppStore } from '../../lib/store';

export function CloudModelPicker() {
  const hosted = useHostedMode();
  const selectedModel = useAppStore((s) => s.selectedModel);
  const setSelectedModel = useAppStore((s) => s.setSelectedModel);
  const compareMode = useAppStore((s) => s.compareMode);
  const setCompareMode = useAppStore((s) => s.setCompareMode);
  const [providers, setProviders] = useState<CloudProviderInfo[]>([]);
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetchCloudProviders()
      .then((rows) => {
        if (cancelled) return;
        setProviders(rows);
        const state = useAppStore.getState();
        if (!state.selectedModel) {
          const first = rows.find((row) => row.ready && row.models[0]);
          if (first?.models[0]) state.setSelectedModel(first.models[0]);
        }
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (!hosted && providers.length === 0) return null;

  return (
    <div className="flex flex-wrap items-center gap-2 min-w-0">
      <div className="relative min-w-0 max-w-full overflow-hidden">
        <button
          type="button"
          className="min-h-11 px-3 rounded-lg text-sm cursor-pointer truncate max-w-[9rem] sm:max-w-xs"
          style={{
            border: '1px solid var(--color-border)',
            background: 'var(--color-surface)',
            color: 'var(--color-text)',
          }}
          onClick={() => setOpen((value) => !value)}
          aria-haspopup="listbox"
          aria-expanded={open}
        >
          {selectedModel || 'Choose a model'}
        </button>
        {open && (
          <div
            className="absolute z-30 mt-1 w-72 max-h-80 overflow-y-auto rounded-xl p-2"
            style={{
              background: 'var(--color-surface)',
              border: '1px solid var(--color-border)',
              boxShadow: 'var(--shadow-lg)',
            }}
            role="listbox"
          >
            {failed && (
              <p className="text-xs px-2 py-1" style={{ color: 'var(--color-error)' }}>
                Could not load models
              </p>
            )}
            {providers.map((provider) => (
              <div key={provider.id} className="mb-2">
                <div
                  className="flex items-center gap-2 px-2 py-1 text-xs font-medium"
                  style={{ color: 'var(--color-text-secondary)' }}
                >
                  <span
                    className="inline-block w-2 h-2 rounded-full"
                    style={{ background: provider.ready ? 'var(--color-success)' : 'var(--color-warning)' }}
                  />
                  {provider.label}
                  {!provider.ready && <span>not ready</span>}
                </div>
                {provider.models.map((model) => (
                  <button
                    key={model}
                    type="button"
                    role="option"
                    aria-selected={model === selectedModel}
                    className="min-h-11 w-full text-left px-3 rounded-lg text-sm cursor-pointer"
                    style={{
                      color: model === selectedModel ? 'var(--color-accent)' : 'var(--color-text)',
                      background: model === selectedModel ? 'var(--color-accent-subtle)' : 'transparent',
                    }}
                    onClick={() => {
                      setSelectedModel(model);
                      setOpen(false);
                    }}
                  >
                    {model}
                  </button>
                ))}
              </div>
            ))}
          </div>
        )}
      </div>
      <button
        type="button"
        className="min-h-11 px-3 rounded-lg text-sm cursor-pointer shrink-0"
        aria-pressed={compareMode}
        onClick={() => setCompareMode(!compareMode)}
        style={{
          border: `1px solid ${compareMode ? 'var(--color-accent)' : 'var(--color-border)'}`,
          background: compareMode ? 'var(--color-accent-subtle)' : 'transparent',
          color: compareMode ? 'var(--color-accent)' : 'var(--color-text-secondary)',
        }}
      >
        <span className="sm:hidden">Compare</span>
        <span className="hidden sm:inline">Compare all 3</span>
      </button>
    </div>
  );
}
