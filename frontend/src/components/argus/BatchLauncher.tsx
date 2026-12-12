import { useEffect, useMemo, useState } from 'react';
import { Play, X } from 'lucide-react';
import type {
  ArgusAgent,
  ArgusBatchEstimate,
  ArgusChecklistItem,
  ArgusChecklistTemplate,
  ArgusProject,
  ArgusProjectScope,
} from '../../lib/api';
import { coreMonitorIds, money, oj } from './tokens';

export interface BatchLaunchRequest {
  name: string;
  agent_ids: string[];
  scope: ArgusProjectScope;
  custom_checklist?: ArgusChecklistItem[];
  max_concurrency: number;
}

const MODES: { id: ArgusProjectScope['mode']; label: string }[] = [
  { id: 'all_active', label: 'All active projects' },
  { id: 'selected', label: 'Selected projects' },
  { id: 'assigned', label: 'Assigned projects' },
  { id: 'filter', label: 'Filter by category or tag' },
];

function newItem(label: string): ArgusChecklistItem {
  return {
    id: `c${Math.random().toString(36).slice(2, 8)}`,
    label,
    category: 'general',
    required: true,
  };
}

export function BatchLauncher({
  agents,
  projects,
  templates,
  estimate,
  busy,
  onEstimate,
  onLaunch,
  onClose,
}: {
  agents: ArgusAgent[];
  projects: ArgusProject[];
  templates: ArgusChecklistTemplate[];
  estimate: ArgusBatchEstimate | null;
  busy?: boolean;
  onEstimate: (agentIds: string[], scope: ArgusProjectScope) => void;
  onLaunch: (request: BatchLaunchRequest) => void;
  onClose: () => void;
}) {
  const [selectedAgents, setSelectedAgents] = useState<string[]>([]);
  const [mode, setMode] = useState<ArgusProjectScope['mode']>('all_active');
  const [projectIds, setProjectIds] = useState<string[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [tags, setTags] = useState<string[]>([]);
  const [query, setQuery] = useState('');
  const [preset, setPreset] = useState('defaults');
  const [items, setItems] = useState<ArgusChecklistItem[]>([]);
  const [name, setName] = useState('');
  const activeProjects = projects.filter((project) => project.is_active);

  const scope = useMemo<ArgusProjectScope>(() => ({
    mode,
    project_ids: mode === 'selected' ? projectIds : [],
    categories: mode === 'filter' ? categories : [],
    tags: mode === 'filter' ? tags : [],
  }), [mode, projectIds, categories, tags]);

  useEffect(() => {
    onEstimate(selectedAgents, scope);
  }, [onEstimate, selectedAgents, scope]);

  const categoryOptions = [...new Set(activeProjects.map((project) => project.category).filter(Boolean))];
  const tagOptions = [...new Set(activeProjects.flatMap((project) => project.tags || []))];
  const visibleProjects = activeProjects.filter((project) => {
    const haystack = `${project.name} ${project.category} ${project.slug} ${(project.tags || []).join(' ')}`.toLowerCase();
    return haystack.includes(query.trim().toLowerCase());
  });

  const toggleAgent = (id: string) => {
    setSelectedAgents((current) => (
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id]
    ));
  };

  const applyPreset = (value: string) => {
    setPreset(value);
    const template = templates.find((item) => item.id === value);
    setItems(template ? template.items.map((item) => ({ ...item })) : []);
  };

  return (
    <div
      className="fixed inset-0 z-40 flex items-start justify-center overflow-y-auto px-4 py-8"
      style={{ background: 'color-mix(in srgb, var(--oj-bg, black) 55%, transparent)' }}
      role="presentation"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="argus-batch-title"
        className="w-full max-w-3xl rounded-2xl p-5 flex flex-col gap-4"
        style={{ background: oj.surface, border: `1px solid ${oj.border}`, color: oj.text }}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="argus-batch-title" className="text-base font-semibold">Run batch</h2>
            <p className="text-xs mt-1" style={{ color: oj.textSecondary }}>
              Manual batches run while autonomy is off. Approval-gated agents wait for a person.
            </p>
          </div>
          <button type="button" aria-label="Close batch launcher" onClick={onClose} className="cursor-pointer">
            <X size={16} />
          </button>
        </div>

        <label className="text-xs flex flex-col gap-1" style={{ color: oj.textTertiary }}>
          Batch name
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="Morning portfolio pass"
            className="px-3 py-2 rounded-lg text-sm outline-none"
            style={{ background: oj.bgSecondary, border: `1px solid ${oj.border}`, color: oj.text }}
          />
        </label>

        <section className="flex flex-col gap-2">
          <div className="flex flex-wrap gap-2">
            <button type="button" className="text-xs px-2 py-1 rounded-lg cursor-pointer" style={{ border: `1px solid ${oj.border}` }} onClick={() => setSelectedAgents(agents.map((agent) => agent.id))}>
              Select all
            </button>
            <button type="button" className="text-xs px-2 py-1 rounded-lg cursor-pointer" style={{ border: `1px solid ${oj.border}` }} onClick={() => setSelectedAgents(coreMonitorIds(agents))}>
              Core 6 monitors
            </button>
          </div>
          <div className="grid sm:grid-cols-2 gap-2">
            {agents.map((agent) => {
              const on = selectedAgents.includes(agent.id);
              return (
                <label
                  key={agent.id}
                  className="flex items-center justify-between gap-2 rounded-lg px-3 py-2 text-sm cursor-pointer"
                  style={{
                    background: on ? oj.accentSubtle : oj.bgSecondary,
                    border: `1px solid ${oj.border}`,
                  }}
                >
                  <span className="flex items-center gap-2 min-w-0">
                    <input
                      type="checkbox"
                      checked={on}
                      onChange={() => toggleAgent(agent.id)}
                      aria-label={agent.name}
                    />
                    <span className="truncate">{agent.name}</span>
                  </span>
                  {agent.requires_approval && (
                    <span className="text-[10px] uppercase tracking-wide shrink-0" style={{ color: oj.warning }}>
                      Needs approval
                    </span>
                  )}
                </label>
              );
            })}
          </div>
        </section>

        <section className="flex flex-col gap-2">
          <div className="text-[11px] uppercase tracking-wide" style={{ color: oj.textTertiary }}>
            Project scope
          </div>
          <div className="flex flex-wrap gap-2" role="group" aria-label="Project scope">
            {MODES.map((item) => (
              <button
                key={item.id}
                type="button"
                aria-pressed={mode === item.id}
                onClick={() => setMode(item.id)}
                className="text-xs px-2.5 py-1.5 rounded-lg cursor-pointer"
                style={{
                  background: mode === item.id ? oj.accentSubtle : 'transparent',
                  border: `1px solid ${oj.border}`,
                  color: oj.text,
                }}
              >
                {item.label}
              </button>
            ))}
          </div>

          {mode === 'selected' && (
            <div className="flex flex-col gap-2">
              <input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search projects"
                aria-label="Search projects"
                className="px-3 py-2 rounded-lg text-sm outline-none"
                style={{ background: oj.bgSecondary, border: `1px solid ${oj.border}`, color: oj.text }}
              />
              <div className="max-h-48 overflow-y-auto flex flex-col gap-1">
                {visibleProjects.map((project) => (
                  <label key={project.id} className="flex items-center gap-2 text-sm px-1 py-1">
                    <input
                      type="checkbox"
                      checked={projectIds.includes(project.id)}
                      aria-label={project.name}
                      onChange={() => {
                        setProjectIds((current) => (
                          current.includes(project.id)
                            ? current.filter((id) => id !== project.id)
                            : [...current, project.id]
                        ));
                      }}
                    />
                    <span>{project.name}</span>
                    {project.category && (
                      <span className="text-[10px] px-1.5 py-0.5 rounded-full" style={{ background: oj.bgTertiary, color: oj.textSecondary }}>
                        {project.category}
                      </span>
                    )}
                    {(project.tags || []).map((tag) => (
                      <span key={tag} className="text-[10px] px-1.5 py-0.5 rounded-full" style={{ background: oj.bgTertiary, color: oj.textSecondary }}>
                        {tag}
                      </span>
                    ))}
                  </label>
                ))}
              </div>
            </div>
          )}

          {mode === 'filter' && (
            <div className="flex flex-col gap-2">
              <div className="flex flex-wrap gap-1.5">
                {categoryOptions.map((category) => (
                  <button
                    key={category}
                    type="button"
                    aria-pressed={categories.includes(category)}
                    onClick={() => setCategories((current) => (
                      current.includes(category)
                        ? current.filter((item) => item !== category)
                        : [...current, category]
                    ))}
                    className="text-[11px] px-2 py-0.5 rounded-full cursor-pointer"
                    style={{
                      background: categories.includes(category) ? oj.accentSubtle : oj.bgTertiary,
                      color: oj.text,
                    }}
                  >
                    {category}
                  </button>
                ))}
                {tagOptions.map((tag) => (
                  <button
                    key={tag}
                    type="button"
                    aria-pressed={tags.includes(tag)}
                    onClick={() => setTags((current) => (
                      current.includes(tag) ? current.filter((item) => item !== tag) : [...current, tag]
                    ))}
                    className="text-[11px] px-2 py-0.5 rounded-full cursor-pointer"
                    style={{
                      background: tags.includes(tag) ? oj.accentSubtle : oj.bgTertiary,
                      color: oj.textSecondary,
                    }}
                  >
                    {tag}
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>

        <section className="flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2">
            <div className="text-[11px] uppercase tracking-wide" style={{ color: oj.textTertiary }}>
              Checklist
            </div>
            <select
              aria-label="Checklist preset"
              value={preset}
              onChange={(event) => applyPreset(event.target.value)}
              className="text-xs rounded-lg px-2 py-1"
              style={{ background: oj.bgSecondary, border: `1px solid ${oj.border}`, color: oj.text }}
            >
              <option value="defaults">Agent defaults</option>
              {templates.map((template) => (
                <option key={template.id} value={template.id}>{template.label}</option>
              ))}
            </select>
          </div>
          {preset === 'defaults' ? (
            <p className="text-xs" style={{ color: oj.textSecondary }}>
              Each agent uses its saved checklist, or a role default.
            </p>
          ) : (
            <div className="flex flex-col gap-1.5">
              {items.map((item, index) => (
                <div key={item.id} className="flex items-center gap-2">
                  <input
                    aria-label={`${item.label} required`}
                    type="checkbox"
                    checked={item.required}
                    onChange={() => {
                      setItems((current) => current.map((entry, entryIndex) => (
                        entryIndex === index ? { ...entry, required: !entry.required } : entry
                      )));
                    }}
                  />
                  <input
                    aria-label={`Checklist item ${index + 1}`}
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
                    aria-label={`Remove ${item.label}`}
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
                onClick={() => setItems((current) => [...current, newItem('New check')])}
              >
                Add item
              </button>
            </div>
          )}
        </section>

        <div
          className="rounded-xl px-3 py-2 text-sm flex flex-wrap items-center justify-between gap-2"
          style={{ background: oj.bgSecondary, border: `1px solid ${oj.border}` }}
          aria-live="polite"
        >
          {estimate ? (
            <span>
              {estimate.agent_count} agents × {estimate.project_count} projects = {estimate.task_count} tasks
              {' · '}
              est. {money(estimate.estimated_cost_usd)}
              {' · '}
              {money(estimate.remaining_daily_budget_usd)} left of {money(estimate.global_daily_budget_usd)}
              {' · '}
              {estimate.approval_gated_count} need approval
            </span>
          ) : (
            <span style={{ color: oj.textSecondary }}>Select agents to estimate the batch.</span>
          )}
          <button
            type="button"
            disabled={busy || !estimate || estimate.task_count === 0 || selectedAgents.length === 0}
            onClick={() => onLaunch({
              name,
              agent_ids: selectedAgents,
              scope,
              custom_checklist: preset === 'defaults' ? undefined : items,
              max_concurrency: 2,
            })}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer disabled:opacity-50"
            style={{ background: oj.accent, color: oj.onAccent }}
          >
            <Play size={12} /> Run batch
          </button>
        </div>
      </div>
    </div>
  );
}
