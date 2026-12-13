import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react';
import { toast } from 'sonner';
import { Crown, Loader2, ShieldAlert } from 'lucide-react';
import {
  approveCosDecision,
  cancelCosDirective,
  createCosDirective,
  executeCosDirective,
  fetchCosDecisions,
  fetchCosDirectives,
  fetchCosSummary,
  generateCosBrief,
  patchCosConfig,
  rejectCosDecision,
  synthesizeCosDirective,
} from '../lib/api';
import { askGuardrailConfirmation } from '../lib/guardrail-confirm';
import type {
  CosBrief,
  CosDecision,
  CosDirective,
  CosRosterAgent,
  CosSummary,
} from '../lib/api';

const TIER_ORDER = ['review', 'monitor', 'actuator'] as const;
const TIER_LABEL: Record<(typeof TIER_ORDER)[number], string> = {
  review: 'Review',
  monitor: 'Monitors',
  actuator: 'Actuators',
};

function money(value: number | undefined): string {
  return `$${(value ?? 0).toFixed(2)}`;
}

function percent(value: number | undefined): number {
  return Math.max(0, Math.min(100, Math.round((value ?? 0) * 100)));
}

export function CosHierarchy({ roster }: { roster: CosRosterAgent[] }) {
  const groups = TIER_ORDER.map((tier) => ({
    tier,
    label: TIER_LABEL[tier],
    agents: roster.filter((agent) => agent.tier === tier),
  })).filter((group) => group.agents.length > 0);

  return (
    <section aria-label="Command hierarchy" className="flex flex-col gap-3">
      <header
        className="rounded-xl px-4 py-3"
        style={{
          background: 'color-mix(in srgb, var(--oj-accent) 14%, var(--oj-surface-elevated))',
          border: '1px solid var(--oj-border)',
          borderRadius: 'var(--oj-radius-lg)',
        }}
      >
        <div className="flex items-center gap-2">
          <Crown size={18} style={{ color: 'var(--oj-accent)' }} />
          <h2 className="text-sm font-semibold" style={{ color: 'var(--oj-text)' }}>
            Master CoS
          </h2>
        </div>
        <p className="text-sm mt-1" style={{ color: 'var(--oj-text-muted)' }}>
          Chief of Staff oversees the Argus roster. Gated build and deploy agents stay in the decision queue.
        </p>
      </header>
      {groups.length === 0 && (
        <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>
          No Argus agents yet. Import a portfolio and Master CoS will oversee it.
        </p>
      )}
      {groups.map((group) => (
        <div key={group.tier}>
          <h3 className="text-xs uppercase tracking-wide mb-2" style={{ color: 'var(--oj-text-muted)' }}>
            {group.label}
          </h3>
          <div className="grid gap-2 md:grid-cols-2">
            {group.agents.map((agent) => (
              <article
                key={agent.id}
                className="px-3 py-2"
                style={{
                  background: 'var(--oj-surface)',
                  border: '1px solid var(--oj-border)',
                  borderRadius: 'var(--oj-radius-md)',
                }}
              >
                <div className="flex items-center justify-between gap-2">
                  <strong className="text-sm" style={{ color: 'var(--oj-text)' }}>
                    {agent.codename}
                  </strong>
                  <span className="text-xs" style={{ color: 'var(--oj-text-muted)' }}>
                    {agent.status}
                  </span>
                </div>
                <p className="text-xs mt-1" style={{ color: 'var(--oj-text-muted)' }}>
                  {agent.name} · {agent.role || 'Argus agent'}
                </p>
                <p className="text-xs mt-2" style={{ color: 'var(--oj-text)' }}>
                  Active batches {agent.active_batches} · P0 {agent.open_p0} · P1 {agent.open_p1}
                  {agent.requires_approval ? ' · approval required' : ''}
                </p>
              </article>
            ))}
          </div>
        </div>
      ))}
    </section>
  );
}

export function DelegationPlan({
  directive,
  busy,
  onDispatch,
}: {
  directive: CosDirective | null;
  busy?: boolean;
  onDispatch?: (directiveId: string) => void;
}) {
  if (!directive) {
    return (
      <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>
        The thinking process and delegation plan appear here after you send a directive.
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-3">
      <div>
        <h3 className="text-sm font-medium" style={{ color: 'var(--oj-text)' }}>
          Thinking process
        </h3>
        <pre
          className="mt-1 text-xs whitespace-pre-wrap"
          style={{ color: 'var(--oj-text-muted)', fontFamily: 'var(--oj-font-mono)' }}
        >
          {directive.reasoning || 'No reasoning recorded.'}
        </pre>
      </div>
      <div>
        <h3 className="text-sm font-medium" style={{ color: 'var(--oj-text)' }}>
          Delegation plan
        </h3>
        <p className="text-xs mt-1" style={{ color: 'var(--oj-text-muted)' }}>
          {directive.plan.reduce((sum, step) => sum + step.task_count, 0)} tasks ·{' '}
          {directive.plan.reduce((sum, step) => sum + step.approval_gated_count, 0)} approval-gated ·{' '}
          {money(directive.estimated_cost_usd)} estimated
        </p>
        <ul className="mt-2 flex flex-col gap-2">
          {directive.plan.map((step) => (
            <li
              key={`${step.step_index}-${step.agent_id}`}
              className="px-3 py-2 text-sm"
              style={{
                background: 'var(--oj-surface)',
                border: '1px solid var(--oj-border)',
                borderRadius: 'var(--oj-radius-md)',
                color: 'var(--oj-text)',
              }}
            >
              <strong>{step.agent_codename}</strong>
              <span style={{ color: 'var(--oj-text-muted)' }}>
                {' '}· {step.scope_mode} · {step.task_count} tasks · {step.approval_gated_count} gated · {money(step.estimated_cost_usd)}
              </span>
              <div className="text-xs mt-1" style={{ color: 'var(--oj-text-muted)' }}>
                {step.checklist_override.join(' · ')}
              </div>
            </li>
          ))}
        </ul>
      </div>
      {directive.status === 'awaiting_confirmation' && onDispatch && (
        <button
          type="button"
          disabled={busy}
          onClick={() => onDispatch(directive.id)}
          className="self-start px-3 py-2 text-sm cursor-pointer"
          style={{
            background: 'var(--oj-accent)',
            color: 'var(--oj-accent-fg)',
            border: 'none',
            borderRadius: 'var(--oj-radius-md)',
          }}
        >
          Approve & Dispatch
        </button>
      )}
    </div>
  );
}

export function CosBriefPanel({
  brief,
  busy,
  onGenerate,
}: {
  brief: CosBrief | null;
  busy?: boolean;
  onGenerate?: () => void;
}) {
  const metrics = brief?.metrics;
  return (
    <section
      aria-label="Executive brief"
      className="px-4 py-3 flex flex-col gap-3"
      style={{
        background: 'var(--oj-surface-elevated)',
        border: '1px solid var(--oj-border)',
        borderRadius: 'var(--oj-radius-lg)',
      }}
    >
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold" style={{ color: 'var(--oj-text)' }}>
          Executive brief
        </h2>
        <button
          type="button"
          disabled={busy}
          onClick={onGenerate}
          className="px-3 py-1.5 text-sm cursor-pointer"
          style={{
            background: 'transparent',
            color: 'var(--oj-text)',
            border: '1px solid var(--oj-border)',
            borderRadius: 'var(--oj-radius-sm)',
          }}
        >
          Generate Brief
        </button>
      </div>
      {!brief && (
        <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>
          Generate a brief across Argus agents, findings, checklists, and Memory Brain notes.
        </p>
      )}
      {brief && (
        <>
          <div>
            <h3 className="text-xs uppercase tracking-wide" style={{ color: 'var(--oj-text-muted)' }}>
              Top priorities
            </h3>
            <ul className="mt-1 text-sm" style={{ color: 'var(--oj-text)' }}>
              {brief.top_priorities.length === 0 && <li>No open findings.</li>}
              {brief.top_priorities.map((item) => (
                <li key={`${item.rank}-${item.title}`}>
                  {item.rank}. [{item.priority}] {item.title}
                  {item.project_name ? ` (${item.project_name})` : ''}
                </li>
              ))}
            </ul>
          </div>
          <div>
            <h3 className="text-xs uppercase tracking-wide" style={{ color: 'var(--oj-text-muted)' }}>
              Cross-project patterns
            </h3>
            <ul className="mt-1 text-sm" style={{ color: 'var(--oj-text)' }}>
              {(metrics?.cross_project_patterns ?? []).length === 0 && <li>None yet.</li>}
              {(metrics?.cross_project_patterns ?? []).map((pattern) => (
                <li key={pattern.category}>
                  {pattern.category}: {pattern.open_findings} open findings
                </li>
              ))}
            </ul>
          </div>
          <p className="text-sm" style={{ color: 'var(--oj-text)' }}>
            Checklist health: pass {metrics?.checklist_pass ?? 0} · warn {metrics?.checklist_warn ?? 0} · fail {metrics?.checklist_fail ?? 0}
          </p>
          <p className="text-sm" style={{ color: 'var(--oj-text)' }}>
            Spend vs budget: {money(metrics?.spend_usd)} / {money(metrics?.budget_usd)}
          </p>
        </>
      )}
    </section>
  );
}

export function CosDecisionQueue({
  decisions,
  busy,
  onApprove,
  onReject,
  onDispatch,
}: {
  decisions: CosDecision[];
  busy?: boolean;
  onApprove?: (taskId: string) => void;
  onReject?: (taskId: string) => void;
  onDispatch?: (directiveId: string) => void;
}) {
  return (
    <section
      aria-label="Decision queue"
      className="px-4 py-3"
      style={{
        background: 'var(--oj-surface-elevated)',
        border: '1px solid var(--oj-border)',
        borderRadius: 'var(--oj-radius-lg)',
      }}
    >
      <h2 className="text-sm font-semibold" style={{ color: 'var(--oj-text)' }}>
        Decision queue
      </h2>
      {decisions.length === 0 && (
        <p className="text-sm mt-2" style={{ color: 'var(--oj-text-muted)' }}>
          Nothing is waiting on a person.
        </p>
      )}
      <ul className="mt-2 flex flex-col gap-2">
        {decisions.map((item, index) => (
          <li
            key={`${item.kind}-${item.task_id || item.directive_id || item.title}-${index}`}
            className="px-3 py-2 text-sm"
            style={{
              background: 'var(--oj-surface)',
              border: '1px solid var(--oj-border)',
              borderRadius: 'var(--oj-radius-md)',
              color: 'var(--oj-text)',
            }}
          >
            <div className="flex items-start justify-between gap-2">
              <div>
                <strong>{item.title}</strong>
                {item.detail && (
                  <p className="text-xs mt-1" style={{ color: 'var(--oj-text-muted)' }}>
                    {item.detail}
                  </p>
                )}
              </div>
              {item.kind === 'approval' && item.task_id && (
                <div className="flex gap-1 shrink-0">
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`Approve ${item.agent_codename || 'task'}`}
                    onClick={() => onApprove?.(item.task_id || '')}
                    className="px-2 py-1 text-xs cursor-pointer"
                    style={{
                      background: 'var(--oj-accent)',
                      color: 'var(--oj-accent-fg)',
                      border: 'none',
                      borderRadius: 'var(--oj-radius-sm)',
                    }}
                  >
                    Approve
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`Reject ${item.agent_codename || 'task'}`}
                    onClick={() => onReject?.(item.task_id || '')}
                    className="px-2 py-1 text-xs cursor-pointer"
                    style={{
                      background: 'transparent',
                      color: 'var(--color-error)',
                      border: '1px solid var(--oj-border)',
                      borderRadius: 'var(--oj-radius-sm)',
                    }}
                  >
                    Reject
                  </button>
                </div>
              )}
              {item.kind === 'directive' && item.directive_id && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onDispatch?.(item.directive_id || '')}
                  className="px-2 py-1 text-xs cursor-pointer shrink-0"
                  style={{
                    background: 'var(--oj-accent)',
                    color: 'var(--oj-accent-fg)',
                    border: 'none',
                    borderRadius: 'var(--oj-radius-sm)',
                  }}
                >
                  Approve & Dispatch
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function CosMissionTracker({
  directives,
  busy,
  onSynthesize,
  onCancel,
  onOpen,
}: {
  directives: CosDirective[];
  busy?: boolean;
  onSynthesize?: (directiveId: string) => void;
  onCancel?: (directiveId: string) => void;
  onOpen?: (directive: CosDirective) => void;
}) {
  return (
    <section aria-label="Mission tracker" className="flex flex-col gap-2">
      <h2 className="text-sm font-semibold" style={{ color: 'var(--oj-text)' }}>
        Mission tracker
      </h2>
      {directives.length === 0 && (
        <p className="text-sm" style={{ color: 'var(--oj-text-muted)' }}>
          No directives yet.
        </p>
      )}
      {directives.map((directive) => {
        const total = directive.batches.reduce((sum, batch) => sum + (batch.task_count || 0), 0) || 1;
        const done = directive.batches.reduce(
          (sum, batch) => sum + (batch.counts?.completed || 0) + (batch.counts?.failed || 0) + (batch.counts?.cancelled || 0),
          0,
        );
        const progress = directive.batches.length === 0 ? 0 : done / total;
        return (
          <article
            key={directive.id}
            className="px-3 py-3"
            style={{
              background: 'var(--oj-surface)',
              border: '1px solid var(--oj-border)',
              borderRadius: 'var(--oj-radius-md)',
            }}
          >
            <button
              type="button"
              onClick={() => onOpen?.(directive)}
              className="text-left w-full cursor-pointer"
              style={{ background: 'transparent', border: 'none', color: 'var(--oj-text)' }}
            >
              <strong className="text-sm">{directive.directive}</strong>
            </button>
            <p className="text-xs mt-1" style={{ color: 'var(--oj-text-muted)' }}>
              {directive.status} · {money(directive.actual_cost_usd)} actual / {money(directive.estimated_cost_usd)} estimated
            </p>
            <div
              className="mt-2 h-1.5 overflow-hidden"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent(progress)}
              aria-label="Batch progress"
              style={{ background: 'var(--oj-bg)', borderRadius: 'var(--oj-radius-sm)' }}
            >
              <div
                className="h-full"
                style={{
                  width: `${percent(progress)}%`,
                  background: 'var(--oj-accent)',
                }}
              />
            </div>
            {directive.reasoning && (
              <details className="mt-2">
                <summary className="text-xs cursor-pointer" style={{ color: 'var(--oj-text-muted)' }}>
                  CoS reasoning
                </summary>
                <pre
                  className="text-xs whitespace-pre-wrap mt-1"
                  style={{ color: 'var(--oj-text-muted)', fontFamily: 'var(--oj-font-mono)' }}
                >
                  {directive.reasoning}
                </pre>
              </details>
            )}
            {directive.executive_summary && (
              <p className="text-xs mt-2 whitespace-pre-wrap" style={{ color: 'var(--oj-text)' }}>
                {directive.executive_summary.slice(0, 500)}
              </p>
            )}
            <div className="flex gap-2 mt-2">
              <button
                type="button"
                disabled={busy || directive.status === 'cancelled'}
                onClick={() => onSynthesize?.(directive.id)}
                className="px-2 py-1 text-xs cursor-pointer"
                style={{
                  background: 'transparent',
                  color: 'var(--oj-text)',
                  border: '1px solid var(--oj-border)',
                  borderRadius: 'var(--oj-radius-sm)',
                }}
              >
                Synthesize Final Report
              </button>
              {directive.status !== 'completed' && directive.status !== 'cancelled' && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onCancel?.(directive.id)}
                  className="px-2 py-1 text-xs cursor-pointer"
                  style={{
                    background: 'transparent',
                    color: 'var(--oj-text-muted)',
                    border: '1px solid var(--oj-border)',
                    borderRadius: 'var(--oj-radius-sm)',
                  }}
                >
                  Cancel
                </button>
              )}
            </div>
          </article>
        );
      })}
    </section>
  );
}

export function CosBoard({
  summary,
  decisions,
  brief,
  directive,
  directives,
  draft,
  busy,
  onDraft,
  onSubmit,
  onDispatch,
  onGenerate,
  onApprove,
  onReject,
  onSynthesize,
  onCancel,
  onOpen,
  onSaveConfig,
}: {
  summary: CosSummary;
  decisions: CosDecision[];
  brief: CosBrief | null;
  directive: CosDirective | null;
  directives: CosDirective[];
  draft: string;
  busy?: boolean;
  onDraft: (value: string) => void;
  onSubmit: (event: FormEvent) => void;
  onDispatch: (directiveId: string) => void;
  onGenerate: () => void;
  onApprove: (taskId: string) => void;
  onReject: (taskId: string) => void;
  onSynthesize: (directiveId: string) => void;
  onCancel: (directiveId: string) => void;
  onOpen: (directive: CosDirective) => void;
  onSaveConfig: (model: string, budget: string) => void;
}) {
  const [model, setModel] = useState(summary.model);
  const [budget, setBudget] = useState(String(summary.daily_budget_usd));
  useEffect(() => {
    setModel(summary.model);
    setBudget(String(summary.daily_budget_usd));
  }, [summary.model, summary.daily_budget_usd]);
  const findings = summary.argus.open_findings;
  return (
    <div className="flex-1 overflow-y-auto px-6 py-8" style={{ color: 'var(--oj-text)', background: 'var(--oj-bg)' }}>
      <div className="max-w-6xl mx-auto w-full flex flex-col gap-5">
        <header className="flex items-start justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <Crown size={18} style={{ color: 'var(--oj-accent)' }} />
              <h1 className="text-lg font-semibold">Master CoS</h1>
            </div>
            <p className="text-sm mt-1 max-w-2xl" style={{ color: 'var(--oj-text-muted)' }}>
              {summary.title} · {summary.model} · {summary.active_directives} active directives · {summary.pending_decisions} decisions
            </p>
          </div>
          {busy && <Loader2 size={16} className="animate-spin" style={{ color: 'var(--oj-text-muted)' }} />}
        </header>

        <CosHierarchy roster={summary.roster} />

        <form
          onSubmit={onSubmit}
          className="flex flex-col gap-2"
          aria-label="Executive directive"
        >
          <label className="text-sm font-medium" htmlFor="cos-directive">
            Command bar
          </label>
          <div className="flex flex-col md:flex-row gap-2">
            <input
              id="cos-directive"
              value={draft}
              onChange={(event) => onDraft(event.target.value)}
              placeholder="Audit active projects for security, QA, and compliance"
              className="flex-1 px-3 py-2 text-sm outline-none"
              style={{
                background: 'var(--oj-surface)',
                color: 'var(--oj-text)',
                border: '1px solid var(--oj-border)',
                borderRadius: 'var(--oj-radius-md)',
              }}
            />
            <button
              type="submit"
              disabled={busy || !draft.trim()}
              className="px-3 py-2 text-sm cursor-pointer"
              style={{
                background: 'var(--oj-accent)',
                color: 'var(--oj-accent-fg)',
                border: 'none',
                borderRadius: 'var(--oj-radius-md)',
              }}
            >
              Plan directive
            </button>
          </div>
          <DelegationPlan directive={directive} busy={busy} onDispatch={onDispatch} />
        </form>

        <div className="grid gap-3 lg:grid-cols-2">
          <CosBriefPanel brief={brief} busy={busy} onGenerate={onGenerate} />
          <CosDecisionQueue
            decisions={decisions}
            busy={busy}
            onApprove={onApprove}
            onReject={onReject}
            onDispatch={onDispatch}
          />
        </div>

        <section
          className="grid gap-2 md:grid-cols-4 text-sm"
          aria-label="Argus rollup"
          style={{ color: 'var(--oj-text)' }}
        >
          <Stat label="Agents" value={String(summary.argus.agents)} />
          <Stat label="Active ventures" value={String(summary.argus.active_ventures)} />
          <Stat label="Open findings" value={`P0 ${findings.P0} · P1 ${findings.P1} · P2 ${findings.P2}`} />
          <Stat
            label="Spend vs budget"
            value={`${money(summary.argus.today_spend_usd)} / ${money(summary.argus.global_daily_budget_usd)}`}
          />
        </section>

        <CosMissionTracker
          directives={directives}
          busy={busy}
          onSynthesize={onSynthesize}
          onCancel={onCancel}
          onOpen={onOpen}
        />

        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            onSaveConfig(model, budget);
          }}
        >
          <label className="text-xs flex flex-col gap-1" style={{ color: 'var(--oj-text-muted)' }}>
            Model
            <input
              aria-label="CoS model"
              value={model}
              onChange={(event) => setModel(event.target.value)}
              className="px-2 py-1 text-sm"
              style={{
                background: 'var(--oj-surface)',
                color: 'var(--oj-text)',
                border: '1px solid var(--oj-border)',
                borderRadius: 'var(--oj-radius-sm)',
              }}
            />
          </label>
          <label className="text-xs flex flex-col gap-1" style={{ color: 'var(--oj-text-muted)' }}>
            Daily budget USD
            <input
              aria-label="CoS daily budget"
              value={budget}
              onChange={(event) => setBudget(event.target.value)}
              className="px-2 py-1 text-sm w-28"
              style={{
                background: 'var(--oj-surface)',
                color: 'var(--oj-text)',
                border: '1px solid var(--oj-border)',
                borderRadius: 'var(--oj-radius-sm)',
              }}
            />
          </label>
          <button
            type="submit"
            disabled={busy}
            className="px-3 py-1.5 text-sm cursor-pointer"
            style={{
              background: 'transparent',
              color: 'var(--oj-text)',
              border: '1px solid var(--oj-border)',
              borderRadius: 'var(--oj-radius-sm)',
            }}
          >
            Save CoS settings
          </button>
        </form>
      </div>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div
      className="px-3 py-2"
      style={{
        background: 'var(--oj-surface)',
        border: '1px solid var(--oj-border)',
        borderRadius: 'var(--oj-radius-md)',
      }}
    >
      <div className="text-xs" style={{ color: 'var(--oj-text-muted)' }}>{label}</div>
      <div>{value}</div>
    </div>
  );
}

export function CosPage() {
  const [summary, setSummary] = useState<CosSummary | null>(null);
  const [decisions, setDecisions] = useState<CosDecision[]>([]);
  const [directives, setDirectives] = useState<CosDirective[]>([]);
  const [brief, setBrief] = useState<CosBrief | null>(null);
  const [directive, setDirective] = useState<CosDirective | null>(null);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    const [nextSummary, nextDecisions, nextDirectives] = await Promise.all([
      fetchCosSummary(),
      fetchCosDecisions(),
      fetchCosDirectives(),
    ]);
    setSummary(nextSummary);
    setDecisions(nextDecisions);
    setDirectives(nextDirectives);
    setBrief((current) => current ?? nextSummary.latest_brief);
  }, []);

  useEffect(() => {
    let cancelled = false;
    refresh().catch((err: unknown) => {
      if (!cancelled) setError(err instanceof Error ? err.message : 'Unable to load Master CoS');
    });
    return () => {
      cancelled = true;
    };
  }, [refresh]);

  const executing = useMemo(
    () => directives.some((item) => item.status === 'executing'),
    [directives],
  );

  useEffect(() => {
    if (!executing) return undefined;
    const timer = window.setInterval(() => {
      refresh().catch(() => undefined);
    }, 4000);
    return () => window.clearInterval(timer);
  }, [executing, refresh]);

  async function run(label: string, action: () => Promise<unknown>) {
    setBusy(true);
    setError('');
    try {
      await action();
      await refresh();
      if (label) toast.success(label);
    } catch (err) {
      const message = err instanceof Error ? err.message : 'CoS request failed';
      setError(message);
      toast.error(message);
    } finally {
      setBusy(false);
    }
  }

  if (!summary) {
    return (
      <div className="flex-1 flex items-center justify-center gap-2" style={{ color: 'var(--oj-text-muted)' }}>
        {error ? <ShieldAlert size={16} /> : <Loader2 size={16} className="animate-spin" />}
        <span>{error || 'Loading Master CoS'}</span>
      </div>
    );
  }

  return (
    <>
      {error && (
        <div className="px-6 pt-4 text-sm" style={{ color: 'var(--color-error)' }} role="alert">
          {error}
        </div>
      )}
      <CosBoard
        summary={summary}
        decisions={decisions}
        brief={brief}
        directive={directive}
        directives={directives}
        draft={draft}
        busy={busy}
        onDraft={setDraft}
        onSubmit={(event) => {
          event.preventDefault();
          const text = draft.trim();
          if (!text) return;
          void run('Plan ready', async () => {
            const created = await createCosDirective(text, false);
            setDirective(created);
            setDraft('');
          });
        }}
        onDispatch={(directiveId) => {
          void run('Dispatched', async () => {
            const updated = await executeCosDirective(directiveId);
            setDirective(updated);
          });
        }}
        onGenerate={() => {
          void run('Brief ready', async () => {
            setBrief(await generateCosBrief());
          });
        }}
        onApprove={(taskId) => {
          void run('Approved', () => approveCosDecision(taskId));
        }}
        onReject={(taskId) => {
          void run('Rejected', () => rejectCosDecision(taskId));
        }}
        onSynthesize={(directiveId) => {
          void run('Report ready', async () => {
            const updated = await synthesizeCosDirective(directiveId);
            setDirective(updated);
          });
        }}
        onCancel={(directiveId) => {
          void run('Cancelled', async () => {
            const updated = await cancelCosDirective(directiveId);
            setDirective(updated);
          });
        }}
        onOpen={setDirective}
        onSaveConfig={(model, budget) => {
          const daily = Number(budget);
          if (!model.trim() || Number.isNaN(daily)) {
            setError('Model and daily budget are required');
            return;
          }
          const raising = daily > summary.daily_budget_usd;
          const headers = raising
            ? askGuardrailConfirmation(
                `Raise the daily budget to $${daily.toFixed(2)}? This confirms a guardrail change.`,
              )
            : undefined;
          if (raising && !headers) return;
          void run('Settings saved', () => patchCosConfig({
            model: model.trim(),
            daily_budget_usd: daily,
          }, headers ?? undefined));
        }}
      />
    </>
  );
}
