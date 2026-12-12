import { forwardRef, useEffect, useImperativeHandle, useRef, type PointerEvent as ReactPointerEvent } from 'react';
import {
  focusFrame,
  layoutTopology,
  type NeuralLayout,
  type PlacedNode,
} from '../../lib/neural-layout';
import type { NeuralFilters, NeuralTopology } from '../../lib/neural-types';
import { readGraphPalette } from '../../lib/theme';

export interface NeuralCanvasHandle {
  zoomBy: (factor: number) => void;
  fit: () => void;
}

interface Props {
  topology: NeuralTopology | null;
  filters: NeuralFilters;
  search: string;
  selectedId: string | null;
  pulse: 'idle' | 'listen' | 'speak';
  onSelect: (id: string | null) => void;
}

interface Camera {
  x: number;
  y: number;
  scale: number;
  fitted: boolean;
}

function roleColor(role: string): string {
  let hash = 0;
  const text = role || 'agent';
  for (let index = 0; index < text.length; index += 1) {
    hash = (hash * 33 + text.charCodeAt(index)) >>> 0;
  }
  return `hsl(${hash % 360} 68% 62%)`;
}

function categoryColor(category: string): string {
  let hash = 0;
  for (let index = 0; index < category.length; index += 1) {
    hash = (hash * 31 + category.charCodeAt(index)) >>> 0;
  }
  return `hsl(${(hash + 40) % 360} 62% 64%)`;
}

function withAlpha(color: string, alpha: number): string {
  const text = color.trim();
  if (text.startsWith('hsl')) {
    const body = text.replace(/^hsla?\(/, '').replace(/\)\s*$/, '').split('/')[0].trim();
    return `hsl(${body} / ${alpha})`;
  }
  const parsed = parseRgb(text);
  if (!parsed) return text;
  return `rgba(${parsed.r}, ${parsed.g}, ${parsed.b}, ${alpha})`;
}

function parseRgb(color: string): { r: number; g: number; b: number } | null {
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color);
  if (hex) {
    const raw = hex[1].length === 3
      ? hex[1].split('').map((part) => part + part).join('')
      : hex[1];
    return {
      r: Number.parseInt(raw.slice(0, 2), 16),
      g: Number.parseInt(raw.slice(2, 4), 16),
      b: Number.parseInt(raw.slice(4, 6), 16),
    };
  }
  const rgb = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/i.exec(color);
  if (!rgb) return null;
  return { r: Number(rgb[1]), g: Number(rgb[2]), b: Number(rgb[3]) };
}

function qPoint(t: number, a: number, c: number, b: number): number {
  const u = 1 - t;
  return u * u * a + 2 * u * t * c + t * t * b;
}

export const NeuralCanvas = forwardRef<NeuralCanvasHandle, Props>(function NeuralCanvas(
  { topology, filters, search, selectedId, pulse, onSelect },
  ref,
) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const propsRef = useRef({ topology, filters, search, selectedId, pulse, onSelect });
  propsRef.current = { topology, filters, search, selectedId, pulse, onSelect };
  const camRef = useRef<Camera>({ x: 0, y: 0, scale: 1, fitted: false });
  const offsetRef = useRef<Record<string, { x: number; y: number }>>({});
  const hoverRef = useRef<string | null>(null);
  const layoutRef = useRef<NeuralLayout | null>(null);
  const dragRef = useRef<{
    id: string | null;
    pan: boolean;
    px: number;
    py: number;
    ox: number;
    oy: number;
    moved: boolean;
  } | null>(null);

  useImperativeHandle(ref, () => ({
    zoomBy(factor: number) {
      const cam = camRef.current;
      cam.scale = Math.min(2.8, Math.max(0.38, cam.scale * factor));
    },
    fit() {
      const canvas = canvasRef.current;
      const layout = layoutRef.current;
      if (!canvas || !layout) return;
      const frame = focusFrame(layout.nodes, canvas.clientWidth, canvas.clientHeight);
      camRef.current = { ...frame, fitted: true };
      offsetRef.current = {};
    },
  }));

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const context = canvas.getContext('2d');
    if (!context) return;
    let frame = 0;
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;

    const resize = () => {
      const rect = canvas.getBoundingClientRect();
      const ratio = window.devicePixelRatio || 1;
      const width = Math.max(1, Math.floor(rect.width * ratio));
      const height = Math.max(1, Math.floor(rect.height * ratio));
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }
    };

    const step = (now: number) => {
      resize();
      const props = propsRef.current;
      const layout = props.topology
        ? layoutTopology(props.topology, props.filters, props.search)
        : { nodes: [], edges: [], clusters: [] };
      layoutRef.current = layout;
      if (!camRef.current.fitted && layout.nodes.length) {
        const next = focusFrame(layout.nodes, canvas.clientWidth, canvas.clientHeight, 110);
        camRef.current = { ...next, fitted: true };
      }
      paint(context, canvas, layout, camRef.current, offsetRef.current, hoverRef.current, props.selectedId, props.pulse, reduce ? now * 0.25 : now);
      frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);

    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const cam = camRef.current;
      const next = Math.min(2.8, Math.max(0.38, cam.scale * (event.deltaY < 0 ? 1.08 : 0.92)));
      const rect = canvas.getBoundingClientRect();
      const sx = event.clientX - rect.left - rect.width / 2;
      const sy = event.clientY - rect.top - rect.height / 2;
      const worldX = (sx - cam.x) / cam.scale;
      const worldY = (sy - cam.y) / cam.scale;
      cam.scale = next;
      cam.x = sx - worldX * next;
      cam.y = sy - worldY * next;
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => {
      cancelAnimationFrame(frame);
      canvas.removeEventListener('wheel', onWheel);
    };
  }, []);

  useEffect(() => {
    const query = search.trim();
    const canvas = canvasRef.current;
    const layout = layoutRef.current;
    if (!query || !canvas || !layout) return;
    const hits = layout.nodes.filter((node) => node.matched && node.kind !== 'core');
    if (!hits.length) return;
    const frame = focusFrame(hits, canvas.clientWidth, canvas.clientHeight, 120);
    camRef.current = {
      x: frame.x,
      y: frame.y,
      scale: Math.max(frame.scale, 1.15),
      fitted: true,
    };
  }, [search, topology]);

  function worldFrom(event: ReactPointerEvent<HTMLCanvasElement>) {
    const canvas = canvasRef.current!;
    const rect = canvas.getBoundingClientRect();
    const cam = camRef.current;
    return {
      x: (event.clientX - rect.left - rect.width / 2 - cam.x) / cam.scale,
      y: (event.clientY - rect.top - rect.height / 2 - cam.y) / cam.scale,
    };
  }

  function nodeAt(point: { x: number; y: number }): PlacedNode | null {
    const layout = layoutRef.current;
    if (!layout) return null;
    const scale = camRef.current.scale;
    for (let index = layout.nodes.length - 1; index >= 0; index -= 1) {
      const node = layout.nodes[index];
      const offset = offsetRef.current[node.id] ?? { x: 0, y: 0 };
      const x = node.x + offset.x;
      const y = node.y + offset.y;
      const hit = Math.max(node.radius + 4, 14 / scale);
      if (Math.hypot(x - point.x, y - point.y) <= hit) return node;
    }
    return null;
  }

  return (
    <canvas
      ref={canvasRef}
      className="oj-neural-canvas"
      aria-label="Central Brain energy map"
      onPointerDown={(event) => {
        const point = worldFrom(event);
        const node = nodeAt(point);
        const offset = node ? offsetRef.current[node.id] ?? { x: 0, y: 0 } : { x: 0, y: 0 };
        dragRef.current = {
          id: node?.id ?? null,
          pan: !node,
          px: event.clientX,
          py: event.clientY,
          ox: offset.x,
          oy: offset.y,
          moved: false,
        };
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={(event) => {
        const drag = dragRef.current;
        const point = worldFrom(event);
        if (!drag) {
          const hover = nodeAt(point)?.id ?? null;
          hoverRef.current = hover;
          event.currentTarget.style.cursor = hover ? 'pointer' : 'grab';
          return;
        }
        const dx = event.clientX - drag.px;
        const dy = event.clientY - drag.py;
        if (Math.hypot(dx, dy) > 3) drag.moved = true;
        if (drag.pan) {
          camRef.current.x += event.clientX - drag.px;
          camRef.current.y += event.clientY - drag.py;
          drag.px = event.clientX;
          drag.py = event.clientY;
          return;
        }
        if (drag.id) {
          const scale = camRef.current.scale || 1;
          offsetRef.current[drag.id] = {
            x: drag.ox + dx / scale,
            y: drag.oy + dy / scale,
          };
        }
      }}
      onPointerUp={(event) => {
        const drag = dragRef.current;
        dragRef.current = null;
        if (!drag) return;
        if (!drag.moved) onSelect(drag.id);
        event.currentTarget.style.cursor = 'grab';
      }}
      onPointerLeave={() => {
        if (!dragRef.current) hoverRef.current = null;
      }}
    />
  );
});

function paint(
  context: CanvasRenderingContext2D,
  canvas: HTMLCanvasElement,
  layout: NeuralLayout,
  camera: Camera,
  offsets: Record<string, { x: number; y: number }>,
  hoverId: string | null,
  selectedId: string | null,
  pulse: 'idle' | 'listen' | 'speak',
  now: number,
) {
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const time = now / 1000;
  const palette = readGraphPalette(getComputedStyle(document.documentElement));
  const font = getComputedStyle(document.documentElement).getPropertyValue('--oj-font-sans').trim()
    || 'system-ui, sans-serif';
  const mono = getComputedStyle(document.documentElement).getPropertyValue('--oj-font-mono').trim()
    || 'ui-monospace, monospace';
  const positions = new Map<string, { x: number; y: number; node: PlacedNode }>();
  for (const node of layout.nodes) {
    const offset = offsets[node.id] ?? { x: 0, y: 0 };
    positions.set(node.id, { x: node.x + offset.x, y: node.y + offset.y, node });
  }

  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  const wash = context.createRadialGradient(width / 2, height / 2, 40, width / 2, height / 2, Math.max(width, height) * 0.65);
  wash.addColorStop(0, withAlpha(palette.node, pulse === 'speak' ? 0.2 : 0.1));
  wash.addColorStop(1, palette.background);
  context.fillStyle = wash;
  context.fillRect(0, 0, width, height);

  context.save();
  context.translate(width / 2 + camera.x, height / 2 + camera.y);
  context.scale(camera.scale, camera.scale);

  for (const cluster of layout.clusters) {
    context.beginPath();
    context.arc(cluster.x, cluster.y, cluster.radius, 0, Math.PI * 2);
    context.fillStyle = withAlpha(categoryColor(cluster.category), 0.08);
    context.fill();
    context.strokeStyle = withAlpha(categoryColor(cluster.category), 0.28);
    context.lineWidth = 1;
    context.stroke();
    context.font = `12px ${mono}`;
    context.fillStyle = palette.label;
    context.textAlign = 'center';
    context.fillText(cluster.category.toUpperCase(), cluster.x, cluster.y + 4);
  }

  const core = positions.get('central-brain');
  if (core) drawRings(context, core.x, core.y, time, palette.node, pulse);

  for (const edge of layout.edges) {
    const a = positions.get(edge.source);
    const b = positions.get(edge.target);
    if (!a || !b) continue;
    drawEdge(context, a.x, a.y, b.x, b.y, edge.energy, edge.id, time, palette.node, pulse === 'speak');
  }

  const labels: PlacedNode[] = [];
  for (const placed of positions.values()) {
    if (placed.node.kind === 'core') continue;
    drawNode(context, placed.x, placed.y, placed.node, time, palette, placed.node.id === hoverId || placed.node.id === selectedId);
    labels.push(placed.node);
  }
  if (core) {
    drawCore(context, core.x, core.y, time, palette, pulse);
  }
  drawLabels(context, labels, positions, camera.scale, hoverId, selectedId, palette, font, mono);
  context.restore();
}

function drawRings(
  context: CanvasRenderingContext2D,
  x: number,
  y: number,
  time: number,
  accent: string,
  pulse: 'idle' | 'listen' | 'speak',
) {
  const speed = pulse === 'speak' ? 0.55 : pulse === 'listen' ? 0.28 : 0.12;
  for (let ring = 0; ring < 3; ring += 1) {
    context.save();
    context.translate(x, y);
    context.rotate(time * speed * (ring % 2 === 0 ? 1 : -1));
    context.beginPath();
    context.arc(0, 0, 58 + ring * 18, 0, Math.PI * 1.35);
    context.strokeStyle = withAlpha(accent, 0.45 - ring * 0.1);
    context.lineWidth = ring === 0 ? 1.6 : 1;
    context.stroke();
    context.restore();
  }
}

function drawEdge(
  context: CanvasRenderingContext2D,
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  energy: number,
  id: string,
  time: number,
  accent: string,
  surge: boolean,
) {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1;
  let hash = 0;
  for (let index = 0; index < id.length; index += 1) hash = (hash + id.charCodeAt(index) * (index + 1)) % 97;
  const bend = (hash % 2 === 0 ? 1 : -1) * Math.min(70, len * 0.16);
  const cx = (x1 + x2) / 2 + (-dy / len) * bend;
  const cy = (y1 + y2) / 2 + (dx / len) * bend;
  const glow = surge ? Math.min(1, energy + 0.25) : energy;
  context.beginPath();
  context.moveTo(x1, y1);
  context.quadraticCurveTo(cx, cy, x2, y2);
  context.strokeStyle = withAlpha(accent, 0.08 + glow * 0.12);
  context.lineWidth = 5 + glow * 3;
  context.stroke();
  context.beginPath();
  context.moveTo(x1, y1);
  context.quadraticCurveTo(cx, cy, x2, y2);
  context.strokeStyle = withAlpha(accent, 0.28 + glow * 0.55);
  context.lineWidth = 1.1 + glow * 0.8;
  context.stroke();
  const packets = glow > 0.85 ? 3 : glow > 0.5 ? 2 : 1;
  const speed = 0.12 + glow * (surge ? 0.55 : 0.32);
  for (let packet = 0; packet < packets; packet += 1) {
    const t = ((time * speed) + packet / packets + hash / 97) % 1;
    const px = qPoint(t, x1, cx, x2);
    const py = qPoint(t, y1, cy, y2);
    context.beginPath();
    context.arc(px, py, 2.4 + glow, 0, Math.PI * 2);
    context.fillStyle = accent;
    context.shadowColor = accent;
    context.shadowBlur = 12;
    context.fill();
    context.shadowBlur = 0;
  }
}

function drawNode(
  context: CanvasRenderingContext2D,
  x: number,
  y: number,
  node: PlacedNode,
  time: number,
  palette: ReturnType<typeof readGraphPalette>,
  hot: boolean,
) {
  const alpha = node.dimmed ? 0.28 : 1;
  context.globalAlpha = alpha;
  if (node.kind === 'database') {
    drawHex(context, x, y, node.radius, palette.node, hot);
  } else if (node.kind === 'agent') {
    const color = roleColor(node.role);
    const halo = node.status === 'pending_approval' ? '#e09a2b' : node.status === 'running' ? palette.node : color;
    const pulseSize = node.status === 'running' ? 6 + Math.sin(time * 4) * 2 : node.status === 'pending_approval' ? 5 : 3;
    context.beginPath();
    context.arc(x, y, node.radius + pulseSize, 0, Math.PI * 2);
    context.strokeStyle = withAlpha(halo, node.status === 'idle' ? 0.35 : 0.85);
    context.lineWidth = node.status === 'running' ? 2.4 : 1.4;
    context.stroke();
    context.beginPath();
    context.arc(x, y, node.radius, 0, Math.PI * 2);
    context.fillStyle = color;
    context.fill();
    context.lineWidth = hot ? 2 : 1;
    context.strokeStyle = hot ? palette.label : withAlpha(palette.label, 0.45);
    context.stroke();
    context.fillStyle = palette.onNode || '#041318';
    context.font = '700 11px sans-serif';
    context.textAlign = 'center';
    context.textBaseline = 'middle';
    context.fillText(node.label.slice(0, 1).toUpperCase(), x, y + 0.5);
  } else {
    const color = categoryColor(node.category || 'project');
    context.beginPath();
    context.arc(x, y, node.radius + 3.5, 0, Math.PI * 2);
    context.fillStyle = withAlpha(color, hot || node.matched ? 0.45 : 0.22);
    context.fill();
    context.beginPath();
    context.arc(x, y, node.radius, 0, Math.PI * 2);
    context.fillStyle = color;
    context.fill();
    if (hot || node.matched) {
      context.lineWidth = 1.5;
      context.strokeStyle = palette.label;
      context.stroke();
    }
  }
  context.globalAlpha = 1;
  context.textAlign = 'left';
  context.textBaseline = 'alphabetic';
}

function drawHex(
  context: CanvasRenderingContext2D,
  x: number,
  y: number,
  radius: number,
  color: string,
  hot: boolean,
) {
  context.beginPath();
  for (let side = 0; side < 6; side += 1) {
    const angle = -Math.PI / 2 + (side / 6) * Math.PI * 2;
    const px = x + Math.cos(angle) * radius;
    const py = y + Math.sin(angle) * radius;
    if (side === 0) context.moveTo(px, py);
    else context.lineTo(px, py);
  }
  context.closePath();
  context.fillStyle = withAlpha(color, 0.85);
  context.fill();
  context.lineWidth = hot ? 2 : 1.2;
  context.strokeStyle = color;
  context.stroke();
}

function drawCore(
  context: CanvasRenderingContext2D,
  x: number,
  y: number,
  time: number,
  palette: ReturnType<typeof readGraphPalette>,
  pulse: 'idle' | 'listen' | 'speak',
) {
  const breathe = 1 + Math.sin(time * (pulse === 'speak' ? 4.4 : 1.7)) * (pulse === 'speak' ? 0.09 : 0.04);
  const radius = 28 * breathe;
  const glow = context.createRadialGradient(x, y, 4, x, y, 70 * breathe);
  glow.addColorStop(0, withAlpha(palette.node, pulse === 'speak' ? 0.95 : 0.8));
  glow.addColorStop(0.45, withAlpha(palette.node, 0.25));
  glow.addColorStop(1, withAlpha(palette.node, 0));
  context.beginPath();
  context.arc(x, y, 68, 0, Math.PI * 2);
  context.fillStyle = glow;
  context.fill();
  context.beginPath();
  context.arc(x, y, radius, 0, Math.PI * 2);
  context.fillStyle = palette.node;
  context.shadowColor = palette.node;
  context.shadowBlur = pulse === 'speak' ? 28 : 16;
  context.fill();
  context.shadowBlur = 0;
  context.beginPath();
  context.arc(x, y, radius * 0.42, 0, Math.PI * 2);
  context.fillStyle = '#f7fbff';
  context.globalAlpha = 0.95;
  context.fill();
  context.globalAlpha = 1;
}

function drawLabels(
  context: CanvasRenderingContext2D,
  nodes: PlacedNode[],
  positions: Map<string, { x: number; y: number; node: PlacedNode }>,
  scale: number,
  hoverId: string | null,
  selectedId: string | null,
  palette: ReturnType<typeof readGraphPalette>,
  font: string,
  mono: string,
) {
  const boxes: Array<{ x: number; y: number; w: number; h: number }> = [];
  const ordered = [...nodes].sort((a, b) => labelRank(b, hoverId, selectedId) - labelRank(a, hoverId, selectedId));
  for (const node of ordered) {
    const placed = positions.get(node.id);
    if (!placed) continue;
    const priority = node.id === hoverId || node.id === selectedId || node.matched || node.kind !== 'project';
    const showProjects = nodes.filter((item) => item.kind === 'project').length <= 24 || scale >= 0.8;
    if (node.kind === 'project' && !priority && !showProjects) continue;
    const full = scale >= 1.25 || priority || node.label.length <= 16;
    const text = full ? node.label : node.shortLabel;
    context.font = `${node.kind === 'agent' ? 12 : 11}px ${node.kind === 'agent' ? mono : font}`;
    const width = context.measureText(text).width;
    const offsets = [
      [node.radius + 8, 4],
      [node.radius + 8, 16],
      [-width - node.radius - 8, 4],
    ];
    let box: { x: number; y: number; w: number; h: number } | null = null;
    for (const [dx, dy] of offsets) {
      const candidate = { x: placed.x + dx, y: placed.y + dy - 11, w: width + 4, h: 14 };
      if (!boxes.some((other) => overlaps(candidate, other))) {
        box = candidate;
        break;
      }
    }
    if (!box && !priority && scale < 1.15) continue;
    const drawAt = box ?? { x: placed.x + node.radius + 8, y: placed.y - 7, w: width, h: 14 };
    boxes.push(drawAt);
    context.lineWidth = 3;
    context.strokeStyle = palette.background;
    context.strokeText(text, drawAt.x, drawAt.y + 11);
    context.fillStyle = node.dimmed ? palette.muted : palette.label;
    context.fillText(text, drawAt.x, drawAt.y + 11);
  }
}

function labelRank(node: PlacedNode, hoverId: string | null, selectedId: string | null): number {
  if (node.id === selectedId) return 5;
  if (node.id === hoverId) return 4;
  if (node.matched) return 3;
  if (node.kind === 'agent') return 2;
  if (node.kind === 'database') return 1;
  return 0;
}

function overlaps(
  a: { x: number; y: number; w: number; h: number },
  b: { x: number; y: number; w: number; h: number },
): boolean {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}
