import { useState } from 'react';
import { X } from 'lucide-react';
import type {
  ArgusAgent,
  ArgusChecklistItem,
  ArgusChecklistTemplate,
  ArgusProject,
  ArgusProjectScope,
} from '../../lib/api';
import { oj } from './tokens';

const MODES: ArgusProjectScope['mode'][] = ['assigned', 'all_active', 'selected', 'filter'];

function blankItem(): ArgusChecklistItem {
  return {
    id: `c${Math.random().toString(36).slice(2, 8)}`,
    label: 'New check',
    category: 'general',
    required: true,
  };
}

export function AgentSettingsDrawer({
  agent,
  projects,
  templates,
  busy,
  onSave,
  onClose,
}: {
  agent: ArgusAgent;
  projects: ArgusProject[];
  templates: ArgusChecklistTemplate[];
  busy?: boolean;
  onSave: (updates: { checklist: ArgusChecklistItem[]; project_scope: ArgusProjectScope }) => void;
  onClose: () => void;
}) {
  const starting = agent.checklist?.length
    ? agent.checklist
    : (agent.effective_checklist || []);
  const scope = agent.project_scope || {
    mode: 'assigned' as const,
    project_ids: [],
    categories: [],
    tags: [],
  };
  const [items, setItems] = useState<ArgusChecklistItem[]>(starting.map((item) => ({ ...item })));
  const [mode, setMode] = useState<ArgusProjectScope['mode']>(scope.mode);
  const [projectIds, setProjectIds] = useState<string[]>(scope.project_ids || []);
  const [categories, setCategories] = useState((scope.categories || []).join(', '));
  const [tags, setTags] = useState((scope.tags || []).join(', '));
  const active = projects.filter((project) => project.is_active);

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end"
      style={{ background: 'color-mix(in srgb, var(--oj-bg, black) 45%, transparent)' }}
      role="presentation"
      onClick={onClose}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-labelledby="argus-agent-settings-title"
        className="h-full w-full max-w-md overflow-y-auto p-5 flex flex-col gap-4"
        style={{ background: oj.surface, borderLeft: `1px solid ${oj.border}`, color: oj.text }}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="argus-agent-settings-title" className="text-base font-semibold">{agent.name}</h2>
            <p className="text-xs mt-1" style={{ color: oj.textSecondary }}>
              Default checklist and the projects a scheduled run rotates through.
            </p>
          </div>
          <button type="button" aria-label="Close agent settings" onClick={onClose} className="cursor-pointer">
            <X size={16} />
          </button>
        </div>

        <section className="flex flex-col gap-2">
          <div className="text-[11px] uppercase tracking-wide" style={{ color: oj.textTertiary }}>
            Scheduled project scope
          </div>
          <div className="flex flex-wrap gap-2">
            {MODES.map((item) => (
              <button
                key={item}
                type="button"
                aria-pressed={mode === item}
                onClick={() => setMode(item)}
                className="text-xs px-2 py-1 rounded-lg cursor-pointer"
                style={{
                  background: mode === item ? oj.accentSubtle : 'transparent',
                  border: `1px solid ${oj.border}`,
                  color: oj.text,
                }}
              >
                {item.replace('_', ' ')}
              </button>
            ))}
          </div>
          {mode === 'selected' && (
            <div className="flex flex-col gap-1 max-h-40 overflow-y-auto">
              {active.map((project) => (
                <label key={project.id} className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={projectIds.includes(project.id)}
                    aria-label={project.name}
                    onChange={() => setProjectIds((current) => (
                      current.includes(project.id)
                        ? current.filter((id) => id !== project.id)
                        : [...current, project.id]
                    ))}
                  />
                  {project.name}
                </label>
              ))}
            </div>
          )}
          {mode === 'filter' && (
            <div className="grid gap-2">
              <input
                aria-label="Categories"
                value={categories}
                onChange={(event) => setCategories(event.target.value)}
                placeholder="Categories, comma separated"
                className="px-3 py-2 rounded-lg text-sm outline-none"
                style={{ background: oj.bgSecondary, border: `1px solid ${oj.border}`, color: oj.text }}
              />
              <input
                aria-label="Tags"
                value={tags}
                onChange={(event) => setTags(event.target.value)}
                placeholder="Tags, comma separated"
                className="px-3 py-2 rounded-lg text-sm outline-none"
                style={{ background: oj.bgSecondary, border: `1px solid ${oj.border}`, color: oj.text }}
              />
            </div>
          )}
        </section>

        <section className="flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <div className="text-[11px] uppercase tracking-wide" style={{ color: oj.textTertiary }}>
              Default checklist
            </div>
            <select
              aria-label="Apply checklist template"
              defaultValue=""
              onChange={(event) => {
                const template = templates.find((item) => item.id === event.target.value);
                if (template) setItems(template.items.map((item) => ({ ...item })));
              }}
              className="text-xs rounded-lg px-2 py-1"
              style={{ background: oj.bgSecondary, border: `1px solid ${oj.border}`, color: oj.text }}
            >
              <option value="">Apply a template</option>
              {templates.map((template) => (
                <option key={template.id} value={template.id}>{template.label}</option>
              ))}
            </select>
          </div>
          {items.map((item, index) => (
            <div key={`${item.id}-${index}`} className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={item.required}
                aria-label={`${item.label} required`}
                onChange={() => setItems((current) => current.map((entry, entryIndex) => (
                  entryIndex === index ? { ...entry, required: !entry.required } : entry
                )))}
              />
              <input
                aria-label={`Agent checklist item ${index + 1}`}
                value={item.label}
                onChange={(event) => {
                  const label = event.target.value;
                  setItems((current) => current.map((entry, entryIndex) => (
                    entryIndex === index ? { ...entry, label } : entry
                  )));
                }}
                className="flex-1 bg-transparent text-sm outline-none"
                style={{ color: oj.text }}
              />
              <button
                type="button"
                className="text-xs cursor-pointer"
                style={{ color: oj.textTertiary }}
                onClick={() => setItems((current) => current.filter((_, entryIndex) => entryIndex !== index))}
              >
                Remove
              </button>
            </div>
          ))}
          <button
            type="button"
            className="text-xs self-start cursor-pointer"
            style={{ color: oj.accent }}
            onClick={() => setItems((current) => [...current, blankItem()])}
          >
            Add item
          </button>
        </section>

        <button
          type="button"
          disabled={busy}
          onClick={() => onSave({
            checklist: items.filter((item) => item.label.trim()),
            project_scope: {
              mode,
              project_ids: mode === 'selected' ? projectIds : [],
              categories: mode === 'filter'
                ? categories.split(',').map((item) => item.trim()).filter(Boolean)
                : [],
              tags: mode === 'filter'
                ? tags.split(',').map((item) => item.trim()).filter(Boolean)
                : [],
            },
          })}
          className="px-3 py-2 rounded-lg text-sm font-medium cursor-pointer disabled:opacity-50"
          style={{ background: oj.accent, color: oj.onAccent }}
        >
          Save checklist and scope
        </button>
      </aside>
    </div>
  );
}
