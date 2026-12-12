import { useState } from 'react';
import { Brain, Check } from 'lucide-react';
import { toast } from 'sonner';
import { rememberBrain } from '../../lib/brain-api';

interface Props {
  title?: string;
  content: string;
  type?: string;
  folder?: string;
  source?: string;
  compact?: boolean;
}

export function SaveToBrainButton({
  title,
  content,
  type = 'memory',
  folder,
  source = 'chat',
  compact = false,
}: Props) {
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  async function onClick() {
    if (busy || saved || !content.trim()) return;
    setBusy(true);
    try {
      await rememberBrain({ title, content, type, folder, source });
      setSaved(true);
      toast.success('Saved to Brain');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not save to Brain');
    } finally {
      setBusy(false);
    }
  }

  return (
    <button
      type="button"
      onClick={() => { void onClick(); }}
      disabled={busy || saved || !content.trim()}
      className={`inline-flex items-center gap-1 rounded cursor-pointer transition-opacity ${
        compact ? 'p-1 opacity-0 group-hover:opacity-100' : 'px-2 py-1 text-[11px]'
      }`}
      style={{ color: saved ? 'var(--color-success)' : 'var(--color-text-tertiary)' }}
      title="Save to Brain"
    >
      {saved ? <Check size={14} /> : <Brain size={14} />}
      {!compact && <span>{saved ? 'Saved' : 'Save to Brain'}</span>}
    </button>
  );
}
