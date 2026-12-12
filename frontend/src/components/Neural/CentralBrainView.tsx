import { useEffect, useMemo, useRef, useState } from 'react';
import { Network } from 'lucide-react';
import { NeuralCanvas, type NeuralCanvasHandle } from './NeuralCanvas';
import { NodeInspector } from './NodeInspector';
import { VoiceCommandBar } from './VoiceCommandBar';
import '../../styles/neural.css';
import { useVoiceControl } from '../../hooks/useVoiceControl';
import { composeBriefing } from '../../lib/neural-brief';
import { neuralContext } from '../../lib/neural-api';
import { DEFAULT_FILTERS, type NeuralFilters, type NeuralTopology, type VoiceControl } from '../../lib/neural-types';

interface Props {
  topology: NeuralTopology | null;
  error?: string | null;
  live: boolean;
  onToggleLive: () => void;
  onRefresh: () => void;
  ask: (prompt: string, context: string) => Promise<string>;
  voice?: VoiceControl;
  initialSelection?: string | null;
}

export function CentralBrainView({
  topology,
  error,
  live,
  onToggleLive,
  onRefresh,
  ask,
  voice: voiceOverride,
  initialSelection = null,
}: Props) {
  const canvasRef = useRef<NeuralCanvasHandle>(null);
  const [filters, setFilters] = useState<NeuralFilters>(DEFAULT_FILTERS);
  const [search, setSearch] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(initialSelection);
  const [draft, setDraft] = useState('');
  const [reply, setReply] = useState('');
  const [replyOpen, setReplyOpen] = useState(false);
  const [thinking, setThinking] = useState(false);
  const [ticker, setTicker] = useState(0);
  const sendRef = useRef<(text: string) => Promise<void>>(async () => {});
  const engine = useVoiceControl({
    onTalkUtterance: (text) => { void sendRef.current(text); },
    onDictation: (text) => setDraft((prev) => `${prev} ${text}`.trim()),
  });
  const voice = voiceOverride ?? engine;
  const categories = useMemo(
    () => [...new Set((topology?.projects ?? []).map((project) => project.category).filter(Boolean))].sort(),
    [topology],
  );

  useEffect(() => {
    if (!topology?.activity_feed.length) return undefined;
    const id = window.setInterval(() => setTicker((value) => value + 1), 4000);
    return () => window.clearInterval(id);
  }, [topology?.activity_feed.length]);

  useEffect(() => {
    if (selectedId && topology && !nodeExists(topology, selectedId)) setSelectedId(null);
  }, [selectedId, topology]);

  const feed = topology?.activity_feed ?? [];
  const current = feed.length ? feed[ticker % feed.length] : null;
  const pulse = voice.speaking || thinking ? 'speak' : voice.talking || voice.listening ? 'listen' : 'idle';

  const send = async (text: string) => {
    const prompt = text.trim();
    if (!prompt || !topology) return;
    setThinking(true);
    setReplyOpen(true);
    try {
      const answer = await ask(prompt, neuralContext(topology));
      setReply(answer);
      if (voice.autoSpeak) voice.speak(answer);
    } catch (err) {
      setReply(err instanceof Error ? err.message : 'The Central Brain could not answer.');
    } finally {
      setThinking(false);
    }
  };
  sendRef.current = send;

  const toggle = (key: keyof NeuralFilters) => {
    setFilters((currentFilters) => ({ ...currentFilters, [key]: !currentFilters[key] }));
  };

  return (
    <div className="oj-neural">
      <NeuralCanvas
        ref={canvasRef}
        topology={topology}
        filters={filters}
        search={search}
        selectedId={selectedId}
        pulse={pulse}
        onSelect={setSelectedId}
      />
      <header className="oj-neural-top oj-glass">
        <Network size={18} color="var(--oj-accent)" aria-hidden="true" />
        <div className="oj-neural-title">
          <strong>Central Brain</strong>
          <span>{live ? 'Live topology' : 'Paused'} · {pulse === 'speak' ? 'Speaking' : pulse === 'listen' ? 'Listening' : 'Steady'}</span>
        </div>
        {topology && (
          <div className="oj-stats">
            <span className="oj-chip">{topology.core.note_count} notes</span>
            <span className="oj-chip">{topology.core.wikilink_count} links</span>
            <span className={`oj-chip${topology.core.autonomy_enabled ? '' : ' is-warn'}`}>
              Autonomy {topology.core.autonomy_enabled ? 'on' : 'off'}
            </span>
            <span className="oj-chip">
              ${topology.core.today_spend_usd.toFixed(2)} / ${topology.core.budget_usd.toFixed(2)}
            </span>
          </div>
        )}
        <div className="oj-neural-actions">
          <button type="button" onClick={() => canvasRef.current?.zoomBy(1.12)} aria-label="Zoom in">+</button>
          <button type="button" onClick={() => canvasRef.current?.zoomBy(0.9)} aria-label="Zoom out">−</button>
          <button type="button" onClick={() => canvasRef.current?.fit()}>Fit</button>
          <button type="button" aria-pressed={live} onClick={onToggleLive}>{live ? 'Live' : 'Paused'}</button>
          <button type="button" onClick={onRefresh}>Refresh</button>
        </div>
      </header>
      <aside className="oj-neural-filters oj-glass" aria-label="Map filters">
        <label>
          Search
          <input
            value={search}
            placeholder="Search projects, agents, tags"
            aria-label="Search projects, agents, tags"
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
        <label>
          Category
          <select
            aria-label="Category"
            value={filters.category}
            onChange={(event) => setFilters((currentFilters) => ({ ...currentFilters, category: event.target.value }))}
          >
            <option value="">All categories</option>
            {categories.map((category) => (
              <option key={category} value={category}>{category}</option>
            ))}
          </select>
        </label>
        <div className="oj-filter-list">
          <Filter label="Projects" on={filters.projects} onClick={() => toggle('projects')} />
          <Filter label="Agents" on={filters.agents} onClick={() => toggle('agents')} />
          <Filter label="DB & Vault" on={filters.databases} onClick={() => toggle('databases')} />
          <Filter label="Project↔Project Energy" on={filters.projectEdges} onClick={() => toggle('projectEdges')} />
          <Filter label="Agent↔Project Energy" on={filters.agentEdges} onClick={() => toggle('agentEdges')} />
          <Filter label="Active Only" on={filters.activeOnly} onClick={() => toggle('activeOnly')} />
        </div>
      </aside>
      {current && (
        <div className="oj-ticker" aria-live="polite">
          {current.title}{current.detail ? ` · ${current.detail}` : ''}
        </div>
      )}
      {selectedId && topology && (
        <NodeInspector topology={topology} selectedId={selectedId} onClose={() => setSelectedId(null)} />
      )}
      <VoiceCommandBar
        voice={voice}
        draft={draft}
        interimPreview={voice.interim}
        thinking={thinking}
        reply={reply}
        replyOpen={replyOpen}
        onDraft={setDraft}
        onSend={() => {
          const text = draft;
          setDraft('');
          void send(text);
        }}
        onBrief={() => {
          if (!topology) return;
          const text = composeBriefing(topology);
          setReply(text);
          setReplyOpen(true);
          voice.speak(text);
        }}
        onToggleReply={() => setReplyOpen((open) => !open)}
      />
      {error && <p className="oj-error" style={{ position: 'absolute', top: 78, left: 248 }}>{error}</p>}
      <ul className="oj-neural-sr">
        {(topology?.projects ?? []).map((project) => <li key={project.id}>{project.name}</li>)}
        {(topology?.agents ?? []).map((agent) => <li key={agent.id}>{agent.codename}</li>)}
      </ul>
    </div>
  );
}

function Filter({ label, on, onClick }: { label: string; on: boolean; onClick: () => void }) {
  return (
    <button type="button" aria-pressed={on} onClick={onClick}>{label}</button>
  );
}

function nodeExists(topology: NeuralTopology, id: string): boolean {
  if (id === topology.core.id) return true;
  return topology.databases.some((item) => item.id === id)
    || topology.agents.some((item) => item.id === id)
    || topology.projects.some((item) => item.id === id);
}
