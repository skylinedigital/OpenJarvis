import { useEffect, useRef, type PointerEvent as ReactPointerEvent } from 'react';
import type { BrainGraphEdge, BrainGraphNode } from '../../lib/brain-api';
import { readGraphPalette } from '../../lib/theme';

const TYPE_COLOR: Record<string, string> = {
  note: '#71717a',
  venture: '#0891b2',
  agent: '#8b5cf6',
  decision: '#f59e0b',
  person: '#16a34a',
  memory: '#6366f1',
  finding: '#dc2626',
};

interface SimNode extends BrainGraphNode {
  x: number;
  y: number;
  vx: number;
  vy: number;
}

interface Props {
  nodes: BrainGraphNode[];
  edges: BrainGraphEdge[];
  selected: string | null;
  onSelect: (slug: string) => void;
}

export function ForceGraph({ nodes, edges, selected, onSelect }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const simRef = useRef<SimNode[]>([]);
  const viewRef = useRef({ x: 0, y: 0, scale: 1 });
  const hoverRef = useRef<string | null>(null);
  const dragRef = useRef<{ id: string | null; pan: boolean; px: number; py: number }>({
    id: null,
    pan: false,
    px: 0,
    py: 0,
  });

  useEffect(() => {
    const previous = new Map(simRef.current.map((node) => [node.slug, node]));
    simRef.current = nodes.map((node, index) => {
      const existing = previous.get(node.slug);
      if (existing) return { ...existing, ...node };
      const angle = (index / Math.max(nodes.length, 1)) * Math.PI * 2;
      return {
        ...node,
        x: Math.cos(angle) * 140,
        y: Math.sin(angle) * 140,
        vx: 0,
        vy: 0,
      };
    });
  }, [nodes]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let frame = 0;
    const context = canvas.getContext('2d');
    if (!context) return;

    const resize = () => {
      const rect = canvas.getBoundingClientRect();
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.max(1, Math.floor(rect.width * ratio));
      canvas.height = Math.max(1, Math.floor(rect.height * ratio));
    };
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(canvas);

    const step = () => {
      const sim = simRef.current;
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      for (let iteration = 0; iteration < 2; iteration += 1) {
        for (let i = 0; i < sim.length; i += 1) {
          for (let j = i + 1; j < sim.length; j += 1) {
            const a = sim[i];
            const b = sim[j];
            let dx = a.x - b.x;
            let dy = a.y - b.y;
            let dist = Math.hypot(dx, dy) || 0.01;
            const force = 900 / (dist * dist);
            dx /= dist;
            dy /= dist;
            if (dragRef.current.id !== a.slug) {
              a.vx += dx * force;
              a.vy += dy * force;
            }
            if (dragRef.current.id !== b.slug) {
              b.vx -= dx * force;
              b.vy -= dy * force;
            }
          }
        }
        const byId = new Map(sim.map((node) => [node.slug, node]));
        for (const edge of edges) {
          const a = byId.get(edge.source);
          const b = byId.get(edge.target);
          if (!a || !b) continue;
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const dist = Math.hypot(dx, dy) || 0.01;
          const delta = (dist - (edge.kind === 'shared_tag' ? 160 : 110)) * 0.008;
          if (dragRef.current.id !== a.slug) {
            a.vx += (dx / dist) * delta;
            a.vy += (dy / dist) * delta;
          }
          if (dragRef.current.id !== b.slug) {
            b.vx -= (dx / dist) * delta;
            b.vy -= (dy / dist) * delta;
          }
        }
        for (const node of sim) {
          if (dragRef.current.id === node.slug) continue;
          node.vx += -node.x * 0.01;
          node.vy += -node.y * 0.01;
          node.vx *= 0.82;
          node.vy *= 0.82;
          node.x += node.vx;
          node.y += node.vy;
        }
      }
      draw(context, width, height);
      frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [edges, selected]);

  function draw(context: CanvasRenderingContext2D, width: number, height: number) {
    const ratio = window.devicePixelRatio || 1;
    const palette = readGraphPalette(getComputedStyle(document.documentElement));
    const font = getComputedStyle(document.documentElement).getPropertyValue('--oj-font-sans').trim()
      || 'system-ui, sans-serif';
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    context.fillStyle = palette.background;
    context.fillRect(0, 0, width, height);
    const view = viewRef.current;
    context.save();
    context.translate(width / 2 + view.x, height / 2 + view.y);
    context.scale(view.scale, view.scale);
    const byId = new Map(simRef.current.map((node) => [node.slug, node]));
    const hover = hoverRef.current;
    for (const edge of edges) {
      const a = byId.get(edge.source);
      const b = byId.get(edge.target);
      if (!a || !b) continue;
      const hot = hover != null && (edge.source === hover || edge.target === hover || edge.source === selected || edge.target === selected);
      context.beginPath();
      context.moveTo(a.x, a.y);
      context.lineTo(b.x, b.y);
      context.strokeStyle = hot
        ? (edge.kind === 'wikilink' ? palette.node : palette.muted)
        : palette.edge;
      context.lineWidth = hot ? 1.8 : 1.15;
      context.stroke();
    }
    for (const node of simRef.current) {
      const color = TYPE_COLOR[node.type] || palette.muted;
      const active = node.slug === selected || node.slug === hover;
      context.beginPath();
      context.arc(node.x, node.y, active ? 9 : 6, 0, Math.PI * 2);
      context.fillStyle = color;
      context.fill();
      context.lineWidth = active || node.pinned ? 2 : 1.25;
      context.strokeStyle = active ? palette.node : palette.label;
      context.stroke();
      context.font = `12px ${font}`;
      context.lineWidth = 4;
      context.strokeStyle = palette.background;
      context.strokeText(node.title, node.x + 12, node.y + 4);
      context.fillStyle = palette.label;
      context.fillText(node.title, node.x + 12, node.y + 4);
    }
    context.restore();
  }

  function worldPoint(event: ReactPointerEvent<HTMLCanvasElement>) {
    const canvas = canvasRef.current!;
    const rect = canvas.getBoundingClientRect();
    const view = viewRef.current;
    return {
      x: (event.clientX - rect.left - rect.width / 2 - view.x) / view.scale,
      y: (event.clientY - rect.top - rect.height / 2 - view.y) / view.scale,
    };
  }

  function nodeAt(point: { x: number; y: number }) {
    for (let index = simRef.current.length - 1; index >= 0; index -= 1) {
      const node = simRef.current[index];
      if (Math.hypot(node.x - point.x, node.y - point.y) < 12) return node;
    }
    return null;
  }

  return (
    <canvas
      ref={canvasRef}
      className="w-full h-full cursor-grab"
      style={{ color: 'var(--color-text)' }}
      onWheel={(event) => {
        event.preventDefault();
        const next = viewRef.current.scale * (event.deltaY > 0 ? 0.92 : 1.08);
        viewRef.current.scale = Math.min(3, Math.max(0.35, next));
      }}
      onPointerMove={(event) => {
        const point = worldPoint(event);
        const drag = dragRef.current;
        if (drag.id) {
          const node = simRef.current.find((item) => item.slug === drag.id);
          if (node) {
            node.x = point.x;
            node.y = point.y;
            node.vx = 0;
            node.vy = 0;
          }
          return;
        }
        if (drag.pan) {
          viewRef.current.x += event.clientX - drag.px;
          viewRef.current.y += event.clientY - drag.py;
          drag.px = event.clientX;
          drag.py = event.clientY;
          return;
        }
        hoverRef.current = nodeAt(point)?.slug ?? null;
      }}
      onPointerDown={(event) => {
        const point = worldPoint(event);
        const node = nodeAt(point);
        dragRef.current = {
          id: node?.slug ?? null,
          pan: node == null,
          px: event.clientX,
          py: event.clientY,
        };
        (event.currentTarget as HTMLCanvasElement).setPointerCapture(event.pointerId);
      }}
      onPointerUp={(event) => {
        const drag = dragRef.current;
        if (drag.id && Math.hypot(event.clientX - drag.px, event.clientY - drag.py) < 4) {
          onSelect(drag.id);
        }
        dragRef.current = { id: null, pan: false, px: 0, py: 0 };
      }}
    />
  );
}
