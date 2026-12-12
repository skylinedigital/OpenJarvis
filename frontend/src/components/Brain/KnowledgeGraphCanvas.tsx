import { useEffect, useRef } from 'react';
import { readGraphPalette, type GraphPalette } from '../../lib/theme';

export interface GraphNode {
  id: string;
  label: string;
  type?: string;
}

export interface GraphEdge {
  source: string;
  target: string;
  label?: string;
}

interface SimNode extends GraphNode {
  x: number;
  y: number;
  vx: number;
  vy: number;
}

function layout(nodes: GraphNode[], edges: GraphEdge[], width: number, height: number): SimNode[] {
  const placed: SimNode[] = nodes.map((node, index) => {
    const angle = (index / Math.max(nodes.length, 1)) * Math.PI * 2;
    const ring = Math.min(width, height) * 0.28;
    return {
      ...node,
      x: width / 2 + Math.cos(angle) * ring,
      y: height / 2 + Math.sin(angle) * ring,
      vx: 0,
      vy: 0,
    };
  });
  const index = new Map(placed.map((node) => [node.id, node]));
  const links = edges
    .map((edge) => {
      const source = index.get(edge.source);
      const target = index.get(edge.target);
      return source && target ? { source, target } : null;
    })
    .filter((link): link is { source: SimNode; target: SimNode } => link !== null);

  for (let step = 0; step < 180; step += 1) {
    for (let i = 0; i < placed.length; i += 1) {
      for (let j = i + 1; j < placed.length; j += 1) {
        const a = placed[i];
        const b = placed[j];
        let dx = a.x - b.x;
        let dy = a.y - b.y;
        let dist = Math.hypot(dx, dy) || 0.01;
        const force = 900 / (dist * dist);
        dx = (dx / dist) * force;
        dy = (dy / dist) * force;
        a.vx += dx;
        a.vy += dy;
        b.vx -= dx;
        b.vy -= dy;
      }
    }
    for (const link of links) {
      const dx = link.target.x - link.source.x;
      const dy = link.target.y - link.source.y;
      const dist = Math.hypot(dx, dy) || 0.01;
      const force = (dist - 110) * 0.02;
      const fx = (dx / dist) * force;
      const fy = (dy / dist) * force;
      link.source.vx += fx;
      link.source.vy += fy;
      link.target.vx -= fx;
      link.target.vy -= fy;
    }
    for (const node of placed) {
      node.vx += (width / 2 - node.x) * 0.01;
      node.vy += (height / 2 - node.y) * 0.01;
      node.vx *= 0.72;
      node.vy *= 0.72;
      node.x = Math.min(width - 36, Math.max(36, node.x + node.vx));
      node.y = Math.min(height - 28, Math.max(28, node.y + node.vy));
    }
  }
  return placed;
}

function paint(
  ctx: CanvasRenderingContext2D,
  nodes: SimNode[],
  edges: GraphEdge[],
  palette: GraphPalette,
  width: number,
  height: number,
) {
  const index = new Map(nodes.map((node) => [node.id, node]));
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = palette.background;
  ctx.fillRect(0, 0, width, height);
  ctx.lineWidth = 1.25;
  ctx.strokeStyle = palette.edge;
  ctx.fillStyle = palette.muted;
  ctx.font = '11px var(--oj-font-mono), ui-monospace, monospace';
  ctx.textAlign = 'center';
  for (const edge of edges) {
    const source = index.get(edge.source);
    const target = index.get(edge.target);
    if (!source || !target) continue;
    ctx.beginPath();
    ctx.moveTo(source.x, source.y);
    ctx.lineTo(target.x, target.y);
    ctx.stroke();
    if (edge.label) {
      ctx.fillStyle = palette.muted;
      ctx.fillText(edge.label, (source.x + target.x) / 2, (source.y + target.y) / 2 - 6);
    }
  }
  for (const node of nodes) {
    ctx.beginPath();
    ctx.fillStyle = palette.node;
    ctx.strokeStyle = palette.label;
    ctx.lineWidth = 1.5;
    ctx.arc(node.x, node.y, 8, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
    ctx.lineWidth = 4;
    ctx.strokeStyle = palette.background;
    ctx.strokeText(node.label, node.x, node.y + 22);
    ctx.fillStyle = palette.label;
    ctx.font = '12px var(--oj-font-sans), system-ui, sans-serif';
    ctx.fillText(node.label, node.x, node.y + 22);
  }
}

export function KnowledgeGraphCanvas({
  nodes,
  edges,
}: {
  nodes: GraphNode[];
  edges: GraphEdge[];
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let frame = 0;
    const draw = () => {
      const parent = canvas.parentElement;
      const width = Math.max(320, parent?.clientWidth ?? 640);
      const height = Math.max(280, parent?.clientHeight ?? 420);
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.floor(width * ratio);
      canvas.height = Math.floor(height * ratio);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      const palette = readGraphPalette(getComputedStyle(document.documentElement));
      const placed = layout(nodes, edges, width, height);
      paint(ctx, placed, edges, palette, width, height);
    };
    draw();
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(draw);
    });
    if (canvas.parentElement) observer.observe(canvas.parentElement);
    const root = document.documentElement;
    const themeObserver = new MutationObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(draw);
    });
    themeObserver.observe(root, {
      attributes: true,
      attributeFilter: ['data-oj-preset', 'data-oj-scheme', 'style', 'class'],
    });
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      themeObserver.disconnect();
    };
  }, [nodes, edges]);

  return (
    <canvas
      ref={canvasRef}
      aria-label="Knowledge graph"
      className="block w-full h-full"
    />
  );
}
