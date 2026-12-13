import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useSearchParams } from 'react-router';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Brain, Pin, Plus, RefreshCw, Search } from 'lucide-react';
import { toast } from 'sonner';
import { ForceGraph } from '../components/Brain/ForceGraph';
import {
  createBrainNote,
  fetchBrainGraph,
  fetchBrainNote,
  fetchBrainNotes,
  fetchBrainSummary,
  rememberBrain,
  syncBrainArgus,
  updateBrainNote,
  type BrainGraphEdge,
  type BrainGraphNode,
  type BrainHit,
  type BrainLink,
  type BrainNote,
  type BrainStats,
  type BrainSummary,
} from '../lib/brain-api';
import { brainLinkTarget, wikilinksToMarkdown } from '../lib/brain-markdown';

const FOLDERS = ['ventures', 'agents', 'decisions', 'argus', 'cos', 'notes'] as const;
const TYPES = ['note', 'venture', 'agent', 'decision', 'person', 'memory', 'finding'] as const;
type Mode = 'editor' | 'split' | 'preview' | 'graph';

const TYPE_COLOR: Record<string, string> = {
  note: 'var(--oj-text-muted)',
  venture: 'var(--oj-accent)',
  agent: 'var(--color-accent-purple)',
  decision: 'var(--color-warning)',
  person: 'var(--color-success)',
  memory: 'var(--oj-accent)',
  finding: 'var(--color-error)',
};

export function BrainPage() {
  const [params] = useSearchParams();
  const noteParam = params.get('note');
  const openedNote = useRef<string | null>(null);
  const [summary, setSummary] = useState<BrainSummary | null>(null);
  const [notes, setNotes] = useState<BrainNote[]>([]);
  const [graph, setGraph] = useState<{ nodes: BrainGraphNode[]; edges: BrainGraphEdge[]; stats: BrainStats } | null>(null);
  const [query, setQuery] = useState('');
  const [folder, setFolder] = useState('');
  const [tag, setTag] = useState('');
  const [selected, setSelected] = useState<string | null>(null);
  const [detailLinks, setDetailLinks] = useState<{ backlinks: BrainLink[]; outlinks: BrainLink[]; related: BrainHit[] }>({
    backlinks: [],
    outlinks: [],
    related: [],
  });
  const [draft, setDraft] = useState<BrainNote | null>(null);
  const [mode, setMode] = useState<Mode>('graph');
  const [saveState, setSaveState] = useState<'saved' | 'saving' | 'unsaved'>('saved');
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [paletteQuery, setPaletteQuery] = useState('');
  const [error, setError] = useState('');

  const reload = useCallback(async () => {
    const [nextSummary, nextNotes, nextGraph] = await Promise.all([
      fetchBrainSummary(),
      fetchBrainNotes({ q: query, folder, tag, limit: 300 }),
      fetchBrainGraph(),
    ]);
    setSummary(nextSummary);
    setNotes(nextNotes);
    setGraph(nextGraph);
  }, [folder, query, tag]);

  useEffect(() => {
    let cancelled = false;
    reload().catch((err: unknown) => {
      if (!cancelled) setError(err instanceof Error ? err.message : 'Unable to load the vault');
    });
    return () => { cancelled = true; };
  }, [reload]);

  useEffect(() => {
    if (!noteParam || openedNote.current === noteParam) return;
    if (!notes.some((note) => note.slug === noteParam)) return;
    openedNote.current = noteParam;
    void openNote(noteParam);
  }, [noteParam, notes]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  async function openNote(slug: string) {
    setSelected(slug);
    setMode((current) => (current === 'graph' ? 'split' : current));
    const detail = await fetchBrainNote(slug);
    setDraft(detail.note);
    setDetailLinks({
      backlinks: detail.backlinks,
      outlinks: detail.outlinks,
      related: detail.related,
    });
    setSaveState('saved');
  }

  async function openTarget(target: string) {
    const known = notes.find((note) => (
      note.slug === target
      || note.title.toLowerCase() === target.toLowerCase()
      || note.aliases.some((alias) => alias.toLowerCase() === target.toLowerCase())
    ));
    if (known) {
      await openNote(known.slug);
      return;
    }
    const created = await createBrainNote({ title: target, content: '', type: 'note', folder: 'notes' });
    await reload();
    await openNote(created.slug);
  }

  useEffect(() => {
    if (!draft || saveState !== 'unsaved') return;
    const handle = window.setTimeout(() => {
      setSaveState('saving');
      updateBrainNote(draft.slug, {
        title: draft.title,
        body: draft.body,
        type: draft.type,
        tags: draft.tags,
        pinned: draft.pinned,
      }).then(async (saved) => {
        setDraft(saved);
        setSaveState('saved');
        await reload();
      }).catch((err: unknown) => {
        setSaveState('unsaved');
        toast.error(err instanceof Error ? err.message : 'Save failed');
      });
    }, 700);
    return () => window.clearTimeout(handle);
  }, [draft, reload, saveState]);

  async function createNote() {
    const created = await createBrainNote({
      title: 'Untitled',
      content: '',
      folder: folder || 'notes',
      type: 'note',
    });
    await reload();
    await openNote(created.slug);
  }

  async function syncArgus() {
    try {
      const result = await syncBrainArgus();
      toast.success(`Synced ${result.ventures} ventures and ${result.agents} agents`);
      await reload();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Argus sync failed');
    }
  }

  const grouped = useMemo(() => {
    const buckets = new Map<string, BrainNote[]>();
    for (const name of FOLDERS) buckets.set(name, []);
    for (const note of notes) {
      const key = note.folder || 'notes';
      buckets.set(key, [...(buckets.get(key) ?? []), note]);
    }
    return [...buckets.entries()];
  }, [notes]);

  const paletteNotes = notes.filter((note) => {
    const needle = paletteQuery.trim().toLowerCase();
    if (!needle) return true;
    const haystack = `${note.title} ${note.slug} ${note.aliases.join(' ')} ${note.tags.join(' ')}`.toLowerCase();
    return haystack.includes(needle);
  }).slice(0, 12);

  const stats = graph?.stats ?? summary?.counts;

  return (
    <div className="flex h-full min-h-0" style={{ color: 'var(--oj-text)', background: 'var(--oj-bg)' }}>
      <aside
        className="w-[240px] shrink-0 flex flex-col min-h-0"
        style={{ borderRight: '1px solid var(--color-border)', background: 'var(--color-bg-secondary)' }}
      >
        <div className="px-3 py-3 flex items-center gap-2">
          <Brain size={16} style={{ color: 'var(--color-accent)' }} />
          <span className="text-sm font-medium">Brain</span>
        </div>
        <div className="px-3 pb-2">
          <label className="flex items-center gap-2 px-2 py-1.5 rounded-lg text-sm" style={{ background: 'var(--color-bg)', border: '1px solid var(--color-border)' }}>
            <Search size={14} style={{ color: 'var(--color-text-tertiary)' }} />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Search vault"
              className="flex-1 bg-transparent outline-none text-sm"
              style={{ color: 'var(--color-text)' }}
            />
          </label>
        </div>
        <div className="flex-1 overflow-y-auto px-2 pb-2">
          {grouped.map(([name, items]) => (
            <div key={name} className="mb-2">
              <button
                type="button"
                className="w-full text-left text-[11px] uppercase tracking-wide px-2 py-1 cursor-pointer"
                style={{ color: folder === name ? 'var(--color-accent)' : 'var(--color-text-tertiary)' }}
                onClick={() => setFolder(folder === name ? '' : name)}
              >
                {name}/ · {items.length}
              </button>
              {items.slice(0, 40).map((note) => (
                <button
                  key={note.slug}
                  type="button"
                  className="w-full text-left px-2 py-1 rounded-md text-sm truncate cursor-pointer"
                  style={{
                    background: selected === note.slug ? 'var(--color-accent-subtle)' : 'transparent',
                    color: 'var(--color-text)',
                  }}
                  onClick={() => { void openNote(note.slug); }}
                >
                  <span className="inline-block w-1.5 h-1.5 rounded-full mr-2" style={{ background: TYPE_COLOR[note.type] || TYPE_COLOR.note }} />
                  {note.title}
                </button>
              ))}
            </div>
          ))}
          <div className="flex flex-wrap gap-1 px-2 pt-2">
            {(summary?.top_tags ?? []).map((item) => (
              <button
                key={item.tag}
                type="button"
                className="text-[11px] px-2 py-0.5 rounded-full cursor-pointer"
                style={{
                  background: tag === item.tag ? 'var(--color-accent-subtle)' : 'var(--color-bg)',
                  color: 'var(--color-text-secondary)',
                  border: '1px solid var(--color-border)',
                }}
                onClick={() => setTag(tag === item.tag ? '' : item.tag)}
              >
                #{item.tag}
              </button>
            ))}
          </div>
        </div>
        <div className="p-2 flex flex-col gap-1" style={{ borderTop: '1px solid var(--color-border)' }}>
          <button type="button" className="flex items-center gap-2 px-2 py-1.5 rounded-lg text-sm cursor-pointer" onClick={() => { void createNote(); }}>
            <Plus size={14} /> New note
          </button>
          <button type="button" className="flex items-center gap-2 px-2 py-1.5 rounded-lg text-sm cursor-pointer" onClick={() => { void syncArgus(); }}>
            <RefreshCw size={14} /> Sync Argus
          </button>
        </div>
      </aside>

      <section className="flex-1 min-w-0 flex flex-col min-h-0">
        <div className="flex items-center gap-2 px-3 py-2" style={{ borderBottom: '1px solid var(--color-border)' }}>
          {(['editor', 'split', 'preview', 'graph'] as Mode[]).map((item) => (
            <button
              key={item}
              type="button"
              className="text-xs px-2 py-1 rounded-md capitalize cursor-pointer"
              style={{
                background: mode === item ? 'var(--color-bg-tertiary)' : 'transparent',
                color: mode === item ? 'var(--color-text)' : 'var(--color-text-secondary)',
              }}
              onClick={() => setMode(item)}
            >
              {item}
            </button>
          ))}
          <span className="ml-auto text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
            {saveState === 'saving' ? 'Saving…' : saveState === 'unsaved' ? 'Unsaved' : 'Saved'}
          </span>
        </div>
        {error && (
          <p className="px-4 py-2 text-sm" style={{ color: 'var(--color-error)' }}>{error}</p>
        )}
        <div className="flex-1 min-h-0">
          {mode === 'graph' || !draft ? (
            graph && graph.nodes.length > 0 ? (
              <ForceGraph
                nodes={graph.nodes}
                edges={graph.edges}
                selected={selected}
                onSelect={(slug) => { void openNote(slug); }}
              />
            ) : (
              <EmptyVault onCreate={() => { void createNote(); }} onSync={() => { void syncArgus(); }} />
            )
          ) : (
            <div className={`h-full min-h-0 grid ${mode === 'split' ? 'grid-cols-2' : 'grid-cols-1'}`}>
              {mode !== 'preview' && (
                <textarea
                  value={draft.body}
                  onChange={(event) => {
                    setDraft({ ...draft, body: event.target.value });
                    setSaveState('unsaved');
                  }}
                  className="h-full w-full resize-none bg-transparent outline-none p-4 text-sm font-mono"
                  style={{ color: 'var(--color-text)' }}
                  spellCheck={false}
                />
              )}
              {mode !== 'editor' && (
                <div className="h-full overflow-y-auto p-4 prose prose-sm max-w-none" style={{ borderLeft: mode === 'split' ? '1px solid var(--color-border)' : undefined }}>
                  <ReactMarkdown
                    remarkPlugins={[remarkGfm]}
                    components={{
                      a: ({ href, children }) => {
                        const target = brainLinkTarget(href);
                        if (!target) return <a href={href}>{children}</a>;
                        return (
                          <button
                            type="button"
                            className="cursor-pointer underline"
                            style={{ color: 'var(--color-accent)' }}
                            onClick={(event) => {
                              event.preventDefault();
                              void openTarget(target);
                            }}
                          >
                            {children}
                          </button>
                        );
                      },
                    }}
                  >
                    {wikilinksToMarkdown(draft.body || '')}
                  </ReactMarkdown>
                </div>
              )}
            </div>
          )}
        </div>
        {draft && mode !== 'graph' && (
          <div className="flex flex-wrap items-center gap-2 px-3 py-2" style={{ borderTop: '1px solid var(--color-border)' }}>
            <input
              value={draft.title}
              onChange={(event) => {
                setDraft({ ...draft, title: event.target.value });
                setSaveState('unsaved');
              }}
              className="bg-transparent outline-none text-sm font-medium min-w-0 flex-1"
              style={{ color: 'var(--color-text)' }}
            />
            <select
              value={draft.type}
              onChange={(event) => {
                setDraft({ ...draft, type: event.target.value });
                setSaveState('unsaved');
              }}
              className="text-xs rounded-md px-2 py-1"
              style={{ background: 'var(--color-bg)', color: 'var(--color-text)', border: '1px solid var(--color-border)' }}
            >
              {TYPES.map((type) => <option key={type} value={type}>{type}</option>)}
            </select>
            <input
              value={draft.tags.join(', ')}
              onChange={(event) => {
                setDraft({
                  ...draft,
                  tags: event.target.value.split(',').map((item) => item.trim()).filter(Boolean),
                });
                setSaveState('unsaved');
              }}
              placeholder="tags"
              className="text-xs bg-transparent outline-none w-32"
              style={{ color: 'var(--color-text-secondary)' }}
            />
            <button
              type="button"
              className="cursor-pointer"
              title={draft.pinned ? 'Unpin' : 'Pin'}
              style={{ color: draft.pinned ? 'var(--color-accent-amber)' : 'var(--color-text-tertiary)' }}
              onClick={() => {
                setDraft({ ...draft, pinned: !draft.pinned });
                setSaveState('unsaved');
              }}
            >
              <Pin size={14} />
            </button>
          </div>
        )}
      </section>

      <aside
        className="w-[280px] shrink-0 overflow-y-auto p-3 hidden lg:block"
        style={{ borderLeft: '1px solid var(--color-border)', background: 'var(--color-bg-secondary)' }}
      >
        <Inspector title="Backlinks" empty="No notes link here yet.">
          {detailLinks.backlinks.map((link) => (
            <LinkRow key={`${link.slug}-${link.context_snippet}`} link={link} onOpen={(slug) => { void openNote(slug); }} />
          ))}
        </Inspector>
        <Inspector title="Outlinks" empty="No wikilinks in this note.">
          {detailLinks.outlinks.map((link) => (
            <LinkRow key={`${link.slug}-${link.link_text}`} link={link} onOpen={(slug) => { void openTarget(link.title || slug); }} />
          ))}
        </Inspector>
        <Inspector title="Related recall" empty="Nothing similar in the vault.">
          {detailLinks.related.map((hit) => (
            <button
              key={hit.slug}
              type="button"
              className="block w-full text-left text-sm py-1 cursor-pointer"
              onClick={() => { void openNote(hit.slug); }}
            >
              <span style={{ color: 'var(--color-text)' }}>{hit.title}</span>
              <span className="block text-[11px] truncate" style={{ color: 'var(--color-text-tertiary)' }}>{hit.snippet}</span>
            </button>
          ))}
        </Inspector>
        <Inspector title="Vault stats" empty="">
          {stats && (
            <ul className="text-sm space-y-1" style={{ color: 'var(--color-text-secondary)' }}>
              <li>{stats.total_notes} notes</li>
              <li>{stats.total_links} links</li>
              <li>{stats.total_tags} tags</li>
              <li>{stats.orphan_count} orphans</li>
            </ul>
          )}
        </Inspector>
      </aside>

      {paletteOpen && (
        <div className="fixed inset-0 z-50 flex items-start justify-center pt-[12vh] px-4" style={{ background: 'rgba(0,0,0,0.45)' }} onClick={() => setPaletteOpen(false)}>
          <div
            className="w-full max-w-lg rounded-xl overflow-hidden"
            style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
            onClick={(event) => event.stopPropagation()}
          >
            <input
              autoFocus
              value={paletteQuery}
              onChange={(event) => setPaletteQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Escape') setPaletteOpen(false);
                if (event.key === 'Enter' && (event.metaKey || event.ctrlKey) && paletteQuery.trim()) {
                  void rememberBrain({
                    title: paletteQuery.trim().slice(0, 80),
                    content: paletteQuery.trim(),
                    type: 'memory',
                    source: 'manual',
                  }).then(async (note) => {
                    setPaletteOpen(false);
                    setPaletteQuery('');
                    await reload();
                    await openNote(note.slug);
                  });
                } else if (event.key === 'Enter' && paletteNotes[0]) {
                  setPaletteOpen(false);
                  void openNote(paletteNotes[0].slug);
                }
              }}
              placeholder="Jump to a note, or ⌘Enter to capture"
              className="w-full px-4 py-3 bg-transparent outline-none text-sm"
              style={{ color: 'var(--color-text)', borderBottom: '1px solid var(--color-border)' }}
            />
            <div className="max-h-80 overflow-y-auto py-1">
              {paletteNotes.map((note) => (
                <button
                  key={note.slug}
                  type="button"
                  className="w-full text-left px-4 py-2 text-sm cursor-pointer"
                  style={{ color: 'var(--color-text)' }}
                  onClick={() => {
                    setPaletteOpen(false);
                    void openNote(note.slug);
                  }}
                >
                  {note.title}
                  <span className="block text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>{note.slug}</span>
                </button>
              ))}
              {paletteQuery.trim() && (
                <p className="px-4 py-2 text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
                  ⌘Enter saves “{paletteQuery.trim().slice(0, 80)}” as a memory
                </p>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function Inspector({ title, empty, children }: { title: string; empty: string; children: ReactNode }) {
  const emptyChild = !children || (Array.isArray(children) && children.length === 0);
  return (
    <section className="mb-4">
      <h2 className="text-[11px] uppercase tracking-wide mb-1" style={{ color: 'var(--color-text-tertiary)' }}>{title}</h2>
      {emptyChild ? <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>{empty}</p> : children}
    </section>
  );
}

function LinkRow({ link, onOpen }: { link: BrainLink; onOpen: (slug: string) => void }) {
  return (
    <button type="button" className="block w-full text-left py-1 cursor-pointer" onClick={() => onOpen(link.slug)}>
      <span className="text-sm" style={{ color: 'var(--color-text)' }}>{link.title}</span>
      {link.context_snippet && (
        <span className="block text-[11px] truncate" style={{ color: 'var(--color-text-tertiary)' }}>{link.context_snippet}</span>
      )}
    </button>
  );
}

function EmptyVault({ onCreate, onSync }: { onCreate: () => void; onSync: () => void }) {
  return (
    <div className="h-full flex flex-col items-center justify-center gap-3 text-sm" style={{ color: 'var(--color-text-secondary)' }}>
      <Brain size={28} style={{ color: 'var(--color-accent)' }} />
      <p>The vault is empty.</p>
      <div className="flex gap-2">
        <button type="button" className="px-3 py-1.5 rounded-lg cursor-pointer" style={{ background: 'var(--color-accent)', color: 'white' }} onClick={onCreate}>New note</button>
        <button type="button" className="px-3 py-1.5 rounded-lg cursor-pointer" style={{ border: '1px solid var(--color-border)' }} onClick={onSync}>Sync Argus</button>
      </div>
    </div>
  );
}
