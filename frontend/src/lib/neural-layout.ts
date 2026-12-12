import type {
  NeuralAgent,
  NeuralDatabase,
  NeuralEdge,
  NeuralFilters,
  NeuralProject,
  NeuralTopology,
} from './neural-types';

export type NodeKind = 'core' | 'database' | 'agent' | 'project';

export interface PlacedNode {
  id: string;
  kind: NodeKind;
  x: number;
  y: number;
  label: string;
  shortLabel: string;
  radius: number;
  status: string;
  role: string;
  category: string;
  health: string;
  matched: boolean;
  dimmed: boolean;
  energy: number;
}

export interface PlacedEdge {
  id: string;
  source: string;
  target: string;
  kind: NeuralEdge['kind'];
  energy: number;
  active: boolean;
}

export interface PlacedCluster {
  category: string;
  x: number;
  y: number;
  radius: number;
}

export interface NeuralLayout {
  nodes: PlacedNode[];
  edges: PlacedEdge[];
  clusters: PlacedCluster[];
}

const DB_RADIUS = 148;
const AGENT_RADIUS = 276;
const PROJECT_RADIUS = 430;
const GOLDEN = Math.PI * (3 - Math.sqrt(5));

function shortLabel(text: string, limit = 16): string {
  const clean = text.trim();
  if (clean.length <= limit) return clean;
  return `${clean.slice(0, limit - 1).trimEnd()}…`;
}

function matches(haystack: string, query: string): boolean {
  return query.length > 0 && haystack.toLowerCase().includes(query);
}

function projectVisible(project: NeuralProject, filters: NeuralFilters): boolean {
  if (!filters.projects) return false;
  if (filters.activeOnly && !project.is_active) return false;
  if (filters.category && project.category !== filters.category) return false;
  return true;
}

function agentVisible(agent: NeuralAgent, filters: NeuralFilters): boolean {
  if (!filters.agents) return false;
  if (filters.activeOnly && agent.status === 'idle') return false;
  return true;
}

export function layoutTopology(
  topology: NeuralTopology,
  filters: NeuralFilters,
  search: string,
): NeuralLayout {
  const query = search.trim().toLowerCase();
  const nodes: PlacedNode[] = [];
  const visible = new Set<string>();

  const coreHit = matches(
    `central brain ${topology.core.id}`,
    query,
  );
  nodes.push({
    id: topology.core.id,
    kind: 'core',
    x: 0,
    y: 0,
    label: 'Central Brain',
    shortLabel: 'Brain',
    radius: 34,
    status: topology.core.active_recall ? 'recall' : 'quiet',
    role: '',
    category: '',
    health: 'ok',
    matched: coreHit,
    dimmed: query.length > 0 && !coreHit,
    energy: 1,
  });
  visible.add(topology.core.id);

  if (filters.databases) {
    topology.databases.forEach((db, index) => {
      const angle = -Math.PI / 2 + (index / Math.max(topology.databases.length, 1)) * Math.PI * 2;
      const hit = matches(`${db.label} ${db.id} ${db.detail}`, query);
      nodes.push(placeDatabase(db, Math.cos(angle) * DB_RADIUS, Math.sin(angle) * DB_RADIUS, hit, query));
      visible.add(db.id);
    });
  }

  const agents = topology.agents.filter((agent) => agentVisible(agent, filters));
  agents.forEach((agent, index) => {
    const angle = -Math.PI / 2 + ((index + 0.5) / Math.max(agents.length, 1)) * Math.PI * 2;
    const hit = matches(`${agent.codename} ${agent.name} ${agent.role} ${agent.model}`, query);
    nodes.push({
      id: agent.id,
      kind: 'agent',
      x: Math.cos(angle) * AGENT_RADIUS,
      y: Math.sin(angle) * AGENT_RADIUS,
      label: agent.codename,
      shortLabel: shortLabel(agent.codename, 14),
      radius: 15,
      status: agent.status,
      role: agent.role,
      category: '',
      health: agent.is_enabled ? 'ok' : 'degraded',
      matched: hit,
      dimmed: query.length > 0 && !hit,
      energy: energyForStatus(agent.status),
    });
    visible.add(agent.id);
  });

  const projects = topology.projects.filter((project) => projectVisible(project, filters));
  const groups = new Map<string, NeuralProject[]>();
  for (const project of projects) {
    const key = project.category.trim() || 'uncategorized';
    groups.set(key, [...(groups.get(key) ?? []), project]);
  }
  const categories = [...groups.keys()].sort((a, b) => a.localeCompare(b));
  const clusters: PlacedCluster[] = [];
  categories.forEach((category, index) => {
    const members = groups.get(category) ?? [];
    const angle = -Math.PI / 2 + (index / Math.max(categories.length, 1)) * Math.PI * 2;
    const spread = categories.length === 1 ? 0.35 : 1;
    const cx = Math.cos(angle) * PROJECT_RADIUS * spread;
    const cy = Math.sin(angle) * PROJECT_RADIUS * (categories.length === 1 ? 0.72 : 1);
    const clusterRadius = 42 + Math.sqrt(members.length) * 30;
    members.forEach((project, member) => {
      const local = members.length === 1
        ? { x: 0, y: 0 }
        : {
            x: Math.cos(member * GOLDEN) * clusterRadius * Math.sqrt((member + 0.55) / members.length),
            y: Math.sin(member * GOLDEN) * clusterRadius * Math.sqrt((member + 0.55) / members.length),
          };
      const hit = matches(
        `${project.name} ${project.slug} ${project.category} ${project.tags.join(' ')}`,
        query,
      );
      nodes.push({
        id: project.id,
        kind: 'project',
        x: cx + local.x,
        y: cy + local.y,
        label: project.name,
        shortLabel: shortLabel(project.name),
        radius: 5.5 + Math.min(4, project.recent_activity_score * 4),
        status: project.is_active ? 'active' : 'inactive',
        role: '',
        category,
        health: project.health_score == null ? '' : String(project.health_score),
        matched: hit,
        dimmed: query.length > 0 && !hit,
        energy: project.recent_activity_score,
      });
      visible.add(project.id);
    });
    clusters.push({ category, x: cx, y: cy, radius: clusterRadius + 28 });
  });

  const edges = topology.edges.filter((edge) => edgeVisible(edge, filters, visible)).map((edge) => ({
    id: edge.id,
    source: edge.source,
    target: edge.target,
    kind: edge.kind,
    energy: edge.energy,
    active: edge.active,
  }));

  return { nodes, edges, clusters };
}

function placeDatabase(
  db: NeuralDatabase,
  x: number,
  y: number,
  hit: boolean,
  query: string,
): PlacedNode {
  return {
    id: db.id,
    kind: 'database',
    x,
    y,
    label: db.label,
    shortLabel: shortLabel(db.label, 18),
    radius: 16,
    status: db.health,
    role: '',
    category: '',
    health: db.health,
    matched: hit,
    dimmed: query.length > 0 && !hit,
    energy: db.health === 'ok' ? 0.8 : 0.35,
  };
}

function energyForStatus(status: string): number {
  if (status === 'running') return 1;
  if (status === 'pending_approval') return 0.78;
  if (status === 'recent') return 0.58;
  return 0.3;
}

function edgeVisible(edge: NeuralEdge, filters: NeuralFilters, visible: Set<string>): boolean {
  if (!visible.has(edge.source) || !visible.has(edge.target)) return false;
  if (edge.kind === 'project_project' && !filters.projectEdges) return false;
  if (edge.kind === 'agent_project' && !filters.agentEdges) return false;
  return true;
}

export function focusFrame(
  nodes: PlacedNode[],
  width: number,
  height: number,
  padding = 72,
): { x: number; y: number; scale: number } {
  if (!nodes.length || width < 2 || height < 2) return { x: 0, y: 0, scale: 1 };
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const node of nodes) {
    minX = Math.min(minX, node.x - node.radius);
    minY = Math.min(minY, node.y - node.radius);
    maxX = Math.max(maxX, node.x + node.radius);
    maxY = Math.max(maxY, node.y + node.radius);
  }
  const worldW = Math.max(120, maxX - minX);
  const worldH = Math.max(120, maxY - minY);
  const scale = Math.min(
    2.4,
    Math.max(0.42, Math.min((width - padding * 2) / worldW, (height - padding * 2) / worldH)),
  );
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  return { x: -cx * scale, y: -cy * scale, scale };
}
