import { useEffect, useState } from 'react';
import { KnowledgeGraphCanvas, type GraphEdge, type GraphNode } from '../components/Brain/KnowledgeGraphCanvas';
import { fetchKnowledgeGraph } from '../lib/api';

const PREVIEW_NODES: GraphNode[] = [
  { id: 'oj', label: 'OpenJarvis', type: 'system' },
  { id: 'chat', label: 'Chat', type: 'surface' },
  { id: 'argus', label: 'Argus', type: 'surface' },
  { id: 'memory', label: 'Memory', type: 'memory' },
  { id: 'tools', label: 'Tools', type: 'tool' },
  { id: 'agents', label: 'Agents', type: 'agent' },
];

const PREVIEW_EDGES: GraphEdge[] = [
  { source: 'oj', target: 'chat', label: 'serves' },
  { source: 'oj', target: 'argus', label: 'watches' },
  { source: 'oj', target: 'memory', label: 'remembers' },
  { source: 'memory', target: 'agents', label: 'grounds' },
  { source: 'tools', target: 'agents', label: 'extends' },
  { source: 'chat', target: 'tools', label: 'calls' },
];

export function BrainPage() {
  const [nodes, setNodes] = useState<GraphNode[]>(PREVIEW_NODES);
  const [edges, setEdges] = useState<GraphEdge[]>(PREVIEW_EDGES);
  const [live, setLive] = useState(false);
  const [note, setNote] = useState('Loading knowledge graph…');

  useEffect(() => {
    let cancelled = false;
    fetchKnowledgeGraph()
      .then((graph) => {
        if (cancelled) return;
        if (graph.nodes.length === 0) {
          setNodes(PREVIEW_NODES);
          setEdges(PREVIEW_EDGES);
          setLive(false);
          setNote('No entities stored yet. Showing the operator map so contrast stays visible.');
          return;
        }
        setNodes(graph.nodes);
        setEdges(graph.edges);
        setLive(true);
        setNote(`${graph.nodes.length} entities · ${graph.edges.length} relations`);
      })
      .catch(() => {
        if (cancelled) return;
        setNodes(PREVIEW_NODES);
        setEdges(PREVIEW_EDGES);
        setLive(false);
        setNote('Knowledge graph is unavailable. Showing the operator map.');
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="flex-1 flex flex-col min-h-0 px-4 pb-4">
      <header className="flex items-end justify-between gap-3 py-3 shrink-0">
        <div>
          <h1 className="text-lg font-semibold" style={{ color: 'var(--color-text)' }}>Brain</h1>
          <p className="text-xs mt-1" style={{ color: 'var(--color-text-secondary)' }}>{note}</p>
        </div>
        <span
          className="text-[10px] uppercase tracking-wider px-2 py-1"
          style={{
            color: live ? 'var(--color-success)' : 'var(--color-text-tertiary)',
            border: '1px solid var(--color-border)',
            borderRadius: 'var(--oj-radius-sm)',
          }}
        >
          {live ? 'Live graph' : 'Preview'}
        </span>
      </header>
      <div
        className="flex-1 min-h-0 overflow-hidden"
        style={{
          border: '1px solid var(--color-border)',
          borderRadius: 'var(--oj-radius-lg)',
          background: 'var(--oj-bg)',
        }}
      >
        <KnowledgeGraphCanvas nodes={nodes} edges={edges} />
      </div>
    </div>
  );
}
