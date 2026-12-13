import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { toast } from 'sonner';
import { SaveToBrainButton } from '../components/Brain/SaveToBrainButton';
import {
  AlertTriangle,
  Check,
  Loader2,
  Play,
  Radar,
  ShieldOff,
  X,
} from 'lucide-react';
import {
  approveArgusTask,
  cancelArgusTask,
  fetchArgusAgents,
  fetchArgusAssignments,
  fetchArgusFindings,
  fetchArgusProjects,
  fetchArgusSummary,
  fetchArgusTasks,
  fetchArgusBatches,
  fetchArgusChecklistTemplates,
  fetchArgusTrace,
  estimateArgusBatch,
  createArgusBatch,
  cancelArgusBatch,
  patchArgusAgent,
  patchArgusFinding,
  patchArgusSettings,
  runArgusAgent,
} from '../lib/api';
import { askGuardrailConfirmation } from '../lib/guardrail-confirm';
import type {
  ArgusAgent,
  ArgusAssignment,
  ArgusBatch,
  ArgusBatchEstimate,
  ArgusChecklistTemplate,
  ArgusFinding,
  ArgusProject,
  ArgusProjectScope,
  ArgusSummary,
  ArgusTask,
  ArgusTaskTrace,
} from '../lib/api';
import { AgentSettingsDrawer } from '../components/argus/AgentSettingsDrawer';
import { BatchBoard } from '../components/argus/BatchBoard';
import { BatchLauncher } from '../components/argus/BatchLauncher';
import { ThinkingInspector } from '../components/argus/ThinkingInspector';

type TabId = 'agents' | 'batches' | 'findings' | 'tasks' | 'ventures';

const EMPTY_SUMMARY: ArgusSummary = {
  agents: 0,
  active_ventures: 0,
  assignments: 0,
  open_findings: { P0: 0, P1: 0, P2: 0 },
  pending_approvals: 0,
  today_spend_usd: 0,
  global_daily_budget_usd: 15,
  autonomy_enabled: false,
};

const TABS: { id: TabId; label: string }[] = [
  { id: 'agents', label: 'Agents' },
  { id: 'batches', label: 'Batches' },
  { id: 'findings', label: 'Findings' },
  { id: 'tasks', label: 'Approvals & Tasks' },
  { id: 'ventures', label: 'Ventures' },
];

function money(value: number): string {
  return `$${value.toFixed(2)}`;
}

function cadenceLabel(agent: ArgusAgent): string {
  if (agent.cron_expr) return agent.cron_expr;
  if (agent.default_interval_ms > 0) {
    const minutes = Math.round(agent.default_interval_ms / 60000);
    if (minutes >= 60 && minutes % 60 === 0) return `Every ${minutes / 60}h`;
    if (minutes >= 1) return `Every ${minutes}m`;
    return `Every ${Math.round(agent.default_interval_ms / 1000)}s`;
  }
  return 'Manual';
}

function priorityColor(priority: string): string {
  if (priority === 'P0') return 'var(--color-error)';
  if (priority === 'P1') return 'var(--color-warning)';
  return 'var(--color-accent)';
}

export function ArgusHud({
  summary,
  busy,
  onToggle,
}: {
  summary: ArgusSummary;
  busy?: boolean;
  onToggle: (enabled: boolean) => void;
}) {
  const on = summary.autonomy_enabled;
  const findings = summary.open_findings;
  return (
    <section
      className="grid gap-3 md:grid-cols-4"
      aria-label="Argus status"
    >
      <button
        type="button"
        onClick={() => onToggle(!on)}
        disabled={busy}
        className="rounded-xl px-4 py-3 text-left cursor-pointer transition-colors"
        style={{
          background: on
            ? 'color-mix(in srgb, var(--color-warning) 14%, var(--color-surface))'
            : 'var(--color-surface)',
          border: `1px solid ${on ? 'var(--color-warning)' : 'var(--color-border)'}`,
        }}
        aria-pressed={on}
      >
        <div className="flex items-center justify-between gap-2">
          <span className="text-[11px] uppercase tracking-wide" style={{ color: 'var(--color-text-tertiary)' }}>
            Autonomy kill switch
          </span>
          {on ? <AlertTriangle size={14} style={{ color: 'var(--color-warning)' }} /> : <ShieldOff size={14} />}
        </div>
        <div className="mt-2 text-lg font-semibold" style={{ color: on ? 'var(--color-warning)' : 'var(--color-text)' }}>
          {on ? 'ON' : 'OFF'}
        </div>
        <p className="mt-1 text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          {on
            ? 'Scheduled agents may dispatch.'
            : 'Scheduled ticks are idle. Run now still works.'}
        </p>
      </button>

      <HudStat
        label="Today's spend"
        value={`${money(summary.today_spend_usd)} / ${money(summary.global_daily_budget_usd)}`}
        hint="Versus the daily budget"
      />
      <HudStat
        label="Open findings"
        value={`P0 ${findings.P0} · P1 ${findings.P1} · P2 ${findings.P2}`}
        hint={`${summary.active_ventures} active ventures`}
      />
      <HudStat
        label="Pending approvals"
        value={String(summary.pending_approvals)}
        hint={`${summary.agents} agents · ${summary.assignments} assignments`}
      />
    </section>
  );
}

function HudStat({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <div
      className="rounded-xl px-4 py-3"
      style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
    >
      <div className="text-[11px] uppercase tracking-wide" style={{ color: 'var(--color-text-tertiary)' }}>
        {label}
      </div>
      <div className="mt-2 text-lg font-semibold" style={{ color: 'var(--color-text)' }}>
        {value}
      </div>
      <p className="mt-1 text-xs" style={{ color: 'var(--color-text-secondary)' }}>{hint}</p>
    </div>
  );
}

export function ArgusPage() {
  const [tab, setTab] = useState<TabId>('agents');
  const [summary, setSummary] = useState<ArgusSummary>(EMPTY_SUMMARY);
  const [agents, setAgents] = useState<ArgusAgent[]>([]);
  const [projects, setProjects] = useState<ArgusProject[]>([]);
  const [assignments, setAssignments] = useState<ArgusAssignment[]>([]);
  const [findings, setFindings] = useState<ArgusFinding[]>([]);
  const [tasks, setTasks] = useState<ArgusTask[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [priorityFilter, setPriorityFilter] = useState<'all' | 'P0' | 'P1' | 'P2'>('all');
  const [ventureQuery, setVentureQuery] = useState('');
  const [selectedTask, setSelectedTask] = useState<string | null>(null);
  const [runTargets, setRunTargets] = useState<Record<string, string>>({});
  const [batches, setBatches] = useState<ArgusBatch[]>([]);
  const [templates, setTemplates] = useState<ArgusChecklistTemplate[]>([]);
  const [launcherOpen, setLauncherOpen] = useState(false);
  const [estimate, setEstimate] = useState<ArgusBatchEstimate | null>(null);
  const [settingsAgentId, setSettingsAgentId] = useState<string | null>(null);
  const [trace, setTrace] = useState<ArgusTaskTrace | null>(null);
  const estimateTimer = useRef<number | null>(null);

  const refresh = useCallback(async () => {
    const [
      nextSummary,
      nextAgents,
      nextProjects,
      nextAssignments,
      nextFindings,
      nextTasks,
      nextBatches,
      nextTemplates,
    ] = await Promise.all([
      fetchArgusSummary(),
      fetchArgusAgents(),
      fetchArgusProjects(),
      fetchArgusAssignments(),
      fetchArgusFindings(),
      fetchArgusTasks(),
      fetchArgusBatches(),
      fetchArgusChecklistTemplates(),
    ]);
    setSummary(nextSummary);
    setAgents(nextAgents);
    setProjects(nextProjects);
    setAssignments(nextAssignments);
    setFindings(nextFindings);
    setTasks(nextTasks);
    setBatches(nextBatches);
    setTemplates(nextTemplates);
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    refresh()
      .then(() => {
        if (!cancelled) setError('');
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Unable to load Argus');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [refresh]);

  useEffect(() => {
    const live = batches.some((batch) => batch.status === 'queued' || batch.status === 'running');
    if (!live) return undefined;
    const timer = window.setInterval(() => {
      void refresh().catch(() => undefined);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [batches, refresh]);

  const requestEstimate = useCallback((agentIds: string[], scope: ArgusProjectScope) => {
    if (estimateTimer.current) window.clearTimeout(estimateTimer.current);
    if (agentIds.length === 0) {
      setEstimate(null);
      return;
    }
    estimateTimer.current = window.setTimeout(() => {
      void estimateArgusBatch({ agent_ids: agentIds, scope })
        .then(setEstimate)
        .catch(() => undefined);
    }, 200);
  }, []);

  const openTrace = (taskId: string) => {
    setSelectedTask(taskId);
    void fetchArgusTrace(taskId)
      .then(setTrace)
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : 'Unable to load the trace');
      });
  };

  const run = async (label: string, action: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await action();
      await refresh();
      setError('');
      if (label) toast.success(label);
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : 'Argus request failed';
      setError(message);
      toast.error(message);
    } finally {
      setBusy(false);
    }
  };

  const settingsAgent = agents.find((agent) => agent.id === settingsAgentId) ?? null;

  const projectsByAgent = useMemo(() => {
    const map = new Map<string, ArgusAssignment[]>();
    for (const assignment of assignments) {
      if (!assignment.is_active) continue;
      const list = map.get(assignment.agent_id) ?? [];
      list.push(assignment);
      map.set(assignment.agent_id, list);
    }
    return map;
  }, [assignments]);

  const visibleFindings = findings.filter((finding) => (
    priorityFilter === 'all' ? true : finding.priority === priorityFilter
  ));
  const pending = tasks.filter((task) => task.status === 'pending_approval');
  const recent = tasks.filter((task) => task.status !== 'pending_approval');
  const openTask = tasks.find((task) => task.id === selectedTask) ?? null;

  const ventureGroups = useMemo(() => {
    const query = ventureQuery.trim().toLowerCase();
    const groups = new Map<string, ArgusProject[]>();
    for (const project of projects) {
      const haystack = `${project.name} ${project.category} ${project.slug} ${project.description}`.toLowerCase();
      if (query && !haystack.includes(query)) continue;
      const key = project.category || 'Uncategorized';
      const list = groups.get(key) ?? [];
      list.push(project);
      groups.set(key, list);
    }
    return [...groups.entries()];
  }, [projects, ventureQuery]);

  return (
    <div className="flex-1 overflow-y-auto px-6 py-8">
      <div className="max-w-6xl mx-auto w-full flex flex-col gap-5">
        <header className="flex items-start justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <Radar size={18} style={{ color: 'var(--color-accent)' }} />
              <h1 className="text-lg font-semibold" style={{ color: 'var(--color-text)' }}>
                Argus Control Plane
              </h1>
            </div>
            <p className="text-sm mt-1 max-w-2xl" style={{ color: 'var(--color-text-secondary)' }}>
              Import, schedule, and approve portfolio agents. Scheduled work stays off until you turn autonomy on.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setLauncherOpen(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer"
              style={{ background: 'var(--color-accent)', color: 'white' }}
            >
              <Play size={12} /> Run batch
            </button>
            {loading && <Loader2 size={16} className="animate-spin" style={{ color: 'var(--color-text-tertiary)' }} />}
          </div>
        </header>

        {error && (
          <div
            className="rounded-lg px-3 py-2 text-sm"
            style={{
              background: 'color-mix(in srgb, var(--color-error) 10%, transparent)',
              color: 'var(--color-error)',
              border: '1px solid color-mix(in srgb, var(--color-error) 30%, transparent)',
            }}
          >
            {error}
          </div>
        )}

        <ArgusHud
          summary={summary}
          busy={busy}
          onToggle={(enabled) => {
            const headers = enabled
              ? askGuardrailConfirmation(
                  'Turn autonomy on? Scheduled agents may act without a new approval. This confirms a guardrail change.',
                )
              : undefined;
            if (enabled && !headers) return;
            void run(enabled ? 'Autonomy is on' : 'Autonomy is off', () => (
              patchArgusSettings({ autonomy_enabled: enabled }, headers ?? undefined)
            ));
          }}
        />

        <div className="flex flex-wrap gap-2" role="tablist">
          {TABS.map((item) => {
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setTab(item.id)}
                className="px-3 py-1.5 rounded-lg text-sm cursor-pointer"
                style={{
                  background: active ? 'var(--color-accent-subtle)' : 'transparent',
                  color: active ? 'var(--color-text)' : 'var(--color-text-secondary)',
                  border: '1px solid var(--color-border)',
                }}
              >
                {item.label}
              </button>
            );
          })}
        </div>

        {tab === 'agents' && (
          <div className="grid gap-3">
            {agents.length === 0 && <EmptyState text="No agents yet. Import a private seed to populate this plane." />}
            {agents.map((agent) => {
              const choices = projectsByAgent.get(agent.id) ?? [];
              const selected = runTargets[agent.id] || choices[0]?.project_id || '';
              return (
                <article
                  key={agent.id}
                  className="rounded-xl p-4"
                  style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="flex items-center gap-3 min-w-0">
                      <span
                        className="w-9 h-9 rounded-lg inline-flex items-center justify-center text-sm font-semibold shrink-0"
                        style={{
                          background: agent.color || 'var(--color-bg-tertiary)',
                          color: 'var(--color-text)',
                        }}
                      >
                        {agent.glyph || agent.name.slice(0, 1)}
                      </span>
                      <div className="min-w-0">
                        <div className="font-medium truncate" style={{ color: 'var(--color-text)' }}>
                          {agent.name}
                          <span className="ml-2 text-xs font-normal" style={{ color: 'var(--color-text-tertiary)' }}>
                            {agent.slug}
                          </span>
                        </div>
                        <div className="text-xs mt-0.5" style={{ color: 'var(--color-text-secondary)' }}>
                          {agent.role || agent.domain || 'Operator'} · {cadenceLabel(agent)} · cap {money(agent.max_daily_spend_usd)}
                        </div>
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      {agent.requires_approval && (
                        <span
                          className="text-[11px] px-2 py-0.5 rounded-full"
                          style={{ background: 'var(--color-bg-tertiary)', color: 'var(--color-warning)' }}
                        >
                          Human-gated
                        </span>
                      )}
                      <button
                        type="button"
                        className="text-xs px-2 py-1 rounded-lg cursor-pointer"
                        style={{ border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
                        onClick={() => setSettingsAgentId(agent.id)}
                      >
                        Checklist & scope
                      </button>
                      <button
                        type="button"
                        className="text-xs px-2 py-1 rounded-lg cursor-pointer"
                        style={{
                          border: '1px solid var(--color-border)',
                          color: agent.is_enabled ? 'var(--color-success)' : 'var(--color-text-tertiary)',
                        }}
                        onClick={() => {
                          void run('', () => patchArgusAgent(agent.id, { is_enabled: !agent.is_enabled }));
                        }}
                      >
                        {agent.is_enabled ? 'Enabled' : 'Disabled'}
                      </button>
                    </div>
                  </div>

                  <div className="grid md:grid-cols-4 gap-2 mt-3">
                    <Field label="Primary model">
                      <input
                        aria-label={`${agent.name} primary model`}
                        defaultValue={agent.primary_model}
                        key={`${agent.id}-primary-${agent.primary_model}`}
                        className="w-full bg-transparent text-sm outline-none"
                        style={{ color: 'var(--color-text)' }}
                        onBlur={(event) => {
                          const value = event.target.value.trim();
                          if (value && value !== agent.primary_model) {
                            void run('Model updated', () => patchArgusAgent(agent.id, { primary_model: value }));
                          }
                        }}
                      />
                    </Field>
                    <Field label="Fallback">
                      <input
                        aria-label={`${agent.name} fallback model`}
                        defaultValue={agent.fallback_model}
                        key={`${agent.id}-fallback-${agent.fallback_model}`}
                        className="w-full bg-transparent text-sm outline-none"
                        style={{ color: 'var(--color-text)' }}
                        onBlur={(event) => {
                          const value = event.target.value.trim();
                          if (value && value !== agent.fallback_model) {
                            void run('Fallback updated', () => patchArgusAgent(agent.id, { fallback_model: value }));
                          }
                        }}
                      />
                    </Field>
                    <Field label="Daily cap (USD)">
                      <input
                        aria-label={`${agent.name} daily spend cap`}
                        defaultValue={String(agent.max_daily_spend_usd)}
                        key={`${agent.id}-cap-${agent.max_daily_spend_usd}`}
                        className="w-full bg-transparent text-sm outline-none"
                        style={{ color: 'var(--color-text)' }}
                        onBlur={(event) => {
                          const value = Number(event.target.value);
                          if (Number.isNaN(value) || value === agent.max_daily_spend_usd) return;
                          const raising = value > agent.max_daily_spend_usd;
                          const headers = raising
                            ? askGuardrailConfirmation(
                                `Raise the daily cap for ${agent.name} to $${value.toFixed(2)}? This confirms a guardrail change.`,
                              )
                            : undefined;
                          if (raising && !headers) {
                            event.target.value = String(agent.max_daily_spend_usd);
                            return;
                          }
                          void run('Spend cap updated', () => (
                            patchArgusAgent(agent.id, { max_daily_spend_usd: value }, headers ?? undefined)
                          ));
                        }}
                      />
                    </Field>
                    <Field label="Venture">
                      <select
                        aria-label={`${agent.name} venture`}
                        value={selected}
                        onChange={(event) => {
                          setRunTargets((current) => ({ ...current, [agent.id]: event.target.value }));
                        }}
                        className="w-full bg-transparent text-sm outline-none"
                        style={{ color: 'var(--color-text)' }}
                      >
                        {choices.length === 0 && <option value="">No assignment</option>}
                        {choices.map((choice) => (
                          <option key={choice.id} value={choice.project_id}>
                            {choice.project_name || choice.project_slug}
                          </option>
                        ))}
                      </select>
                    </Field>
                  </div>

                  <div className="mt-3 flex justify-end">
                    <button
                      type="button"
                      disabled={busy || !selected}
                      onClick={() => {
                        void run('Run queued', () => runArgusAgent(agent.id, selected));
                      }}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer disabled:opacity-50"
                      style={{ background: 'var(--color-accent)', color: 'white' }}
                    >
                      <Play size={12} /> Run now
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        )}

        {tab === 'batches' && (
          <BatchBoard
            batches={batches}
            busy={busy}
            onCancel={(batchId) => {
              void run('Batch cancelled', () => cancelArgusBatch(batchId));
            }}
            onOpenTask={openTrace}
          />
        )}

        {tab === 'findings' && (
          <div className="flex flex-col gap-3">
            <div className="flex gap-2">
              {(['all', 'P0', 'P1', 'P2'] as const).map((priority) => (
                <button
                  key={priority}
                  type="button"
                  onClick={() => setPriorityFilter(priority)}
                  className="px-2.5 py-1 rounded-lg text-xs cursor-pointer"
                  style={{
                    border: '1px solid var(--color-border)',
                    color: priorityFilter === priority ? 'var(--color-text)' : 'var(--color-text-secondary)',
                    background: priorityFilter === priority ? 'var(--color-bg-tertiary)' : 'transparent',
                  }}
                >
                  {priority === 'all' ? 'All' : priority}
                </button>
              ))}
            </div>
            {visibleFindings.length === 0 && <EmptyState text="No findings in this filter." />}
            {visibleFindings.map((finding) => (
              <article
                key={finding.id}
                className="rounded-xl p-4"
                style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
              >
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-semibold" style={{ color: priorityColor(finding.priority) }}>
                        {finding.priority}
                      </span>
                      <span className="text-sm font-medium" style={{ color: 'var(--color-text)' }}>
                        {finding.title}
                      </span>
                    </div>
                    <p className="text-sm mt-1" style={{ color: 'var(--color-text-secondary)' }}>
                      {finding.summary}
                    </p>
                    <p className="text-[11px] mt-2" style={{ color: 'var(--color-text-tertiary)' }}>
                      {finding.status}
                    </p>
                    <SaveToBrainButton
                      title={finding.title}
                      content={`${finding.priority}: ${finding.title}\n\n${finding.summary}`}
                      type="finding"
                      folder="argus"
                      source="argus"
                    />
                  </div>
                  <div className="flex gap-1 shrink-0">
                    {(['acknowledged', 'resolved', 'dismissed'] as const).map((status) => (
                      <button
                        key={status}
                        type="button"
                        className="text-[11px] px-2 py-1 rounded-lg cursor-pointer capitalize"
                        style={{ border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
                        onClick={() => {
                          void run('', () => patchArgusFinding(finding.id, { status }));
                        }}
                      >
                        {status}
                      </button>
                    ))}
                  </div>
                </div>
              </article>
            ))}
          </div>
        )}

        {tab === 'tasks' && (
          <div className="grid lg:grid-cols-[minmax(0,1fr)_320px] gap-3">
            <div className="flex flex-col gap-3">
              <h2 className="text-sm font-medium" style={{ color: 'var(--color-text)' }}>
                Waiting for approval
              </h2>
              {pending.length === 0 && <EmptyState text="No tasks are waiting for a person." />}
              {pending.map((task) => (
                <TaskRow
                  key={task.id}
                  task={task}
                  agents={agents}
                  projects={projects}
                  selected={selectedTask === task.id}
                  onSelect={() => openTrace(task.id)}
                  actions={(
                    <>
                      <button
                        type="button"
                        className="inline-flex items-center gap-1 text-xs px-2 py-1 rounded-lg cursor-pointer"
                        style={{ background: 'var(--color-accent)', color: 'white' }}
                        onClick={() => { void run('Approved', () => approveArgusTask(task.id)); }}
                      >
                        <Check size={12} /> Approve
                      </button>
                      <button
                        type="button"
                        className="inline-flex items-center gap-1 text-xs px-2 py-1 rounded-lg cursor-pointer"
                        style={{ border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
                        onClick={() => { void run('Cancelled', () => cancelArgusTask(task.id)); }}
                      >
                        <X size={12} /> Cancel
                      </button>
                    </>
                  )}
                />
              ))}
              <h2 className="text-sm font-medium mt-2" style={{ color: 'var(--color-text)' }}>
                Recent runs
              </h2>
              {recent.length === 0 && <EmptyState text="No task runs yet." />}
              {recent.map((task) => (
                <TaskRow
                  key={task.id}
                  task={task}
                  agents={agents}
                  projects={projects}
                  selected={selectedTask === task.id}
                  onSelect={() => openTrace(task.id)}
                />
              ))}
            </div>
            <aside
              className="rounded-xl p-4 h-fit"
              style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
            >
              <h2 className="text-sm font-medium" style={{ color: 'var(--color-text)' }}>Output</h2>
              {openTask ? (
                <div className="mt-3 text-sm whitespace-pre-wrap" style={{ color: 'var(--color-text-secondary)' }}>
                  <div className="text-xs mb-2" style={{ color: 'var(--color-text-tertiary)' }}>
                    {openTask.model_used || 'model pending'}
                    {openTask.provider_used ? ` · ${openTask.provider_used}` : ''}
                    {openTask.fallback_used ? ' · fallback' : ''}
                    {openTask.estimated_cost_usd ? ` · ${money(openTask.estimated_cost_usd)}` : ''}
                  </div>
                  {openTask.output_text || openTask.error_text || 'No output yet.'}
                </div>
              ) : (
                <p className="text-sm mt-3" style={{ color: 'var(--color-text-tertiary)' }}>
                  Select a task to read its output.
                </p>
              )}
            </aside>
          </div>
        )}

        {tab === 'ventures' && (
          <div className="flex flex-col gap-4">
            <input
              value={ventureQuery}
              onChange={(event) => setVentureQuery(event.target.value)}
              placeholder="Search ventures"
              aria-label="Search ventures"
              className="px-3 py-2 rounded-lg text-sm outline-none"
              style={{
                background: 'var(--color-surface)',
                border: '1px solid var(--color-border)',
                color: 'var(--color-text)',
              }}
            />
            {ventureGroups.length === 0 && <EmptyState text="No ventures match." />}
            {ventureGroups.map(([category, group]) => (
              <section key={category}>
                <h2 className="text-xs uppercase tracking-wide mb-2" style={{ color: 'var(--color-text-tertiary)' }}>
                  {category}
                </h2>
                <div className="grid gap-2">
                  {group.map((project) => {
                    const chips = assignments.filter((item) => item.project_id === project.id && item.is_active);
                    return (
                      <article
                        key={project.id}
                        className="rounded-xl px-4 py-3"
                        style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div>
                            <div className="text-sm font-medium" style={{ color: 'var(--color-text)' }}>
                              {project.name}
                            </div>
                            <p className="text-xs mt-1" style={{ color: 'var(--color-text-secondary)' }}>
                              {project.description || project.notes || project.slug}
                            </p>
                          </div>
                          <div className="text-xs shrink-0" style={{ color: 'var(--color-text-tertiary)' }}>
                            {project.health_score == null ? 'No score' : `Health ${project.health_score}`}
                          </div>
                        </div>
                        <div className="flex flex-wrap gap-1.5 mt-2">
                          {chips.length === 0 && (
                            <span className="text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
                              No agents assigned
                            </span>
                          )}
                          {chips.map((chip) => (
                            <span
                              key={chip.id}
                              className="text-[11px] px-2 py-0.5 rounded-full"
                              style={{ background: 'var(--color-bg-tertiary)', color: 'var(--color-text-secondary)' }}
                            >
                              {chip.agent_name || chip.agent_slug}
                            </span>
                          ))}
                        </div>
                      </article>
                    );
                  })}
                </div>
              </section>
            ))}
          </div>
        )}

        {launcherOpen && (
          <BatchLauncher
            agents={agents}
            projects={projects}
            templates={templates}
            estimate={estimate}
            busy={busy}
            onEstimate={requestEstimate}
            onLaunch={(request) => {
              void run('Batch started', async () => {
                await createArgusBatch(request);
                setLauncherOpen(false);
              });
            }}
            onClose={() => setLauncherOpen(false)}
          />
        )}
        {trace && <ThinkingInspector trace={trace} onClose={() => setTrace(null)} />}
        {settingsAgent && (
          <AgentSettingsDrawer
            agent={settingsAgent}
            projects={projects}
            templates={templates}
            busy={busy}
            onClose={() => setSettingsAgentId(null)}
            onSave={(updates) => {
              void run('Checklist saved', async () => {
                await patchArgusAgent(settingsAgent.id, {
                  checklist: updates.checklist,
                  project_scope: updates.project_scope,
                });
                setSettingsAgentId(null);
              });
            }}
          />
        )}
      </div>
    </div>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label
      className="rounded-lg px-2.5 py-1.5"
      style={{ background: 'var(--color-bg-secondary)', border: '1px solid var(--color-border)' }}
    >
      <div className="text-[10px] uppercase tracking-wide mb-0.5" style={{ color: 'var(--color-text-tertiary)' }}>
        {label}
      </div>
      {children}
    </label>
  );
}

function EmptyState({ text }: { text: string }) {
  return (
    <div
      className="rounded-xl px-4 py-8 text-center text-sm"
      style={{ color: 'var(--color-text-tertiary)', border: '1px dashed var(--color-border)' }}
    >
      {text}
    </div>
  );
}

function TaskRow({
  task,
  agents,
  projects,
  selected,
  onSelect,
  actions,
}: {
  task: ArgusTask;
  agents: ArgusAgent[];
  projects: ArgusProject[];
  selected: boolean;
  onSelect: () => void;
  actions?: ReactNode;
}) {
  const agent = agents.find((item) => item.id === task.agent_id);
  const project = projects.find((item) => item.id === task.project_id);
  return (
    <button
      type="button"
      onClick={onSelect}
      className="rounded-xl p-3 text-left cursor-pointer"
      style={{
        background: selected ? 'var(--color-accent-subtle)' : 'var(--color-surface)',
        border: '1px solid var(--color-border)',
      }}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="text-sm" style={{ color: 'var(--color-text)' }}>
          {agent?.name || task.agent_id}
          <span className="text-xs ml-2" style={{ color: 'var(--color-text-tertiary)' }}>
            {project?.name || 'No venture'} · {task.status.replace(/_/g, ' ')}
          </span>
        </div>
        <div className="flex items-center gap-2" onClick={(event) => event.stopPropagation()}>
          {task.fallback_used && (
            <span className="text-[11px] px-2 py-0.5 rounded-full" style={{ color: 'var(--color-warning)' }}>
              Fallback
            </span>
          )}
          {task.model_used && (
            <span className="text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
              {task.model_used}{task.provider_used ? ` · ${task.provider_used}` : ''}
            </span>
          )}
          {actions}
        </div>
      </div>
    </button>
  );
}
