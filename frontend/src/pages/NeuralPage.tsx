import { useCallback, useEffect, useState } from 'react';
import { CentralBrainView } from '../components/Neural/CentralBrainView';
import { askNeuralBrain, fetchNeuralTopology } from '../lib/neural-api';
import type { NeuralTopology } from '../lib/neural-types';
import { useAppStore } from '../lib/store';

export function NeuralPage() {
  const model = useAppStore((state) => state.selectedModel);
  const [topology, setTopology] = useState<NeuralTopology | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [live, setLive] = useState(true);

  const load = useCallback(async () => {
    try {
      setTopology(await fetchNeuralTopology());
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Topology unavailable');
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!live) return undefined;
    const id = window.setInterval(() => {
      void load();
    }, 10_000);
    return () => window.clearInterval(id);
  }, [live, load]);

  const ask = useCallback(async (prompt: string, context: string) => {
    return askNeuralBrain(model || 'default', context, prompt);
  }, [model]);

  return (
    <CentralBrainView
      topology={topology}
      error={error}
      live={live}
      onToggleLive={() => setLive((value) => !value)}
      onRefresh={() => { void load(); }}
      ask={ask}
    />
  );
}
