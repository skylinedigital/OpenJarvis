import { apiFetch } from './api';

export interface BrainSettings {
  auto_recall_chat: boolean;
  auto_recall_argus: boolean;
  auto_store_argus: boolean;
}

export interface BrainNote {
  id: string;
  slug: string;
  title: string;
  type: string;
  folder: string;
  tags: string[];
  aliases: string[];
  source: string;
  pinned: boolean;
  created_at: string;
  updated_at: string;
  body: string;
  content?: string;
  snippet?: string;
  score?: number;
}

export interface BrainLink {
  slug: string;
  title: string;
  link_text: string;
  context_snippet: string;
  resolved: boolean;
}

export interface BrainHit {
  slug: string;
  title: string;
  type: string;
  folder: string;
  tags: string[];
  pinned: boolean;
  snippet: string;
  score: number;
  neighbor: boolean;
  via: string | null;
}

export interface BrainGraphNode {
  slug: string;
  title: string;
  type: string;
  folder: string;
  tags: string[];
  link_count: number;
  pinned: boolean;
}

export interface BrainGraphEdge {
  source: string;
  target: string;
  kind: 'wikilink' | 'shared_tag';
}

export interface BrainStats {
  total_notes: number;
  total_links: number;
  total_tags: number;
  orphan_count: number;
}

export interface BrainSummary {
  counts: BrainStats;
  top_tags: { tag: string; count: number }[];
  recent: BrainNote[];
  settings: BrainSettings;
}

export interface BrainNoteDetail {
  note: BrainNote;
  backlinks: BrainLink[];
  outlinks: BrainLink[];
  related: BrainHit[];
}

async function brainRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(path, init);
  if (!response.ok) {
    let detail = `Brain request failed (${response.status})`;
    try {
      const body = await response.json() as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      /* keep the status line */
    }
    throw new Error(detail);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function fetchBrainSummary(): Promise<BrainSummary> {
  return brainRequest<BrainSummary>('/v1/brain/summary');
}

export function fetchBrainNotes(params: {
  q?: string;
  folder?: string;
  tag?: string;
  type?: string;
  limit?: number;
} = {}): Promise<BrainNote[]> {
  const search = new URLSearchParams();
  if (params.q) search.set('q', params.q);
  if (params.folder) search.set('folder', params.folder);
  if (params.tag) search.set('tag', params.tag);
  if (params.type) search.set('type', params.type);
  if (params.limit) search.set('limit', String(params.limit));
  const query = search.toString();
  return brainRequest<{ notes: BrainNote[] }>(
    `/v1/brain/notes${query ? `?${query}` : ''}`,
  ).then((data) => data.notes);
}

export function fetchBrainNote(slug: string): Promise<BrainNoteDetail> {
  return brainRequest<BrainNoteDetail>(`/v1/brain/notes/${slug.split('/').map(encodeURIComponent).join('/')}`);
}

export function createBrainNote(note: {
  title: string;
  content?: string;
  type?: string;
  folder?: string;
  tags?: string[];
  pinned?: boolean;
  source?: string;
}): Promise<BrainNote> {
  return brainRequest<{ note: BrainNote }>('/v1/brain/notes', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(note),
  }).then((data) => data.note);
}

export function updateBrainNote(
  slug: string,
  updates: Partial<Pick<BrainNote, 'title' | 'body' | 'type' | 'folder' | 'tags' | 'pinned' | 'aliases'>>,
): Promise<BrainNote> {
  return brainRequest<{ note: BrainNote }>(
    `/v1/brain/notes/${slug.split('/').map(encodeURIComponent).join('/')}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(updates),
    },
  ).then((data) => data.note);
}

export function rememberBrain(memory: {
  title?: string;
  content: string;
  type?: string;
  tags?: string[];
  folder?: string;
  source?: string;
}): Promise<BrainNote> {
  return brainRequest<{ note: BrainNote }>('/v1/brain/remember', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(memory),
  }).then((data) => data.note);
}

export function fetchBrainGraph(): Promise<{
  nodes: BrainGraphNode[];
  edges: BrainGraphEdge[];
  stats: BrainStats;
}> {
  return brainRequest('/v1/brain/graph');
}

export function syncBrainArgus(): Promise<{
  agents: number;
  ventures: number;
  created: number;
  updated: number;
  unchanged: number;
}> {
  return brainRequest('/v1/brain/sync-argus', { method: 'POST' });
}
