import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { PRIMARY_NAV } from '../components/nav';
import { CosBoard } from './CosPage';
import type { CosBrief, CosDecision, CosDirective, CosSummary } from '../lib/api';

const summary: CosSummary = {
  codename: 'MASTER_COS',
  title: 'Chief of Staff',
  model: 'claude-sonnet-4-6',
  fallback_model: 'openrouter/auto',
  status: 'ready',
  daily_budget_usd: 5,
  today_spend_usd: 0,
  brief_focus: 'Priorities',
  active_directives: 1,
  latest_brief: null,
  pending_decisions: 2,
  argus: {
    agents: 3,
    active_ventures: 2,
    assignments: 3,
    open_findings: { P0: 1, P1: 0, P2: 2 },
    pending_approvals: 1,
    today_spend_usd: 1.5,
    global_daily_budget_usd: 15,
    autonomy_enabled: false,
  },
  roster: [
    {
      id: 'agt-sentinel',
      codename: 'SENTINEL',
      name: 'Sample Sentinel',
      role: 'Review signals',
      tier: 'review',
      status: 'idle',
      is_enabled: true,
      requires_approval: false,
      active_batches: 0,
      open_p0: 1,
      open_p1: 0,
      open_p2: 0,
    },
    {
      id: 'agt-recon',
      codename: 'RECON',
      name: 'Sample Recon',
      role: 'Routine monitor',
      tier: 'monitor',
      status: 'idle',
      is_enabled: true,
      requires_approval: false,
      active_batches: 1,
      open_p0: 0,
      open_p1: 1,
      open_p2: 0,
    },
    {
      id: 'agt-forge',
      codename: 'FORGE',
      name: 'Sample Forge',
      role: 'Draft a change',
      tier: 'actuator',
      status: 'idle',
      is_enabled: true,
      requires_approval: true,
      active_batches: 1,
      open_p0: 0,
      open_p1: 0,
      open_p2: 0,
    },
  ],
};

const directive: CosDirective = {
  id: 'dir-1',
  directive: 'Deploy the sample sites',
  status: 'awaiting_confirmation',
  reasoning: 'Thinking\n- Matched build to Sample Forge.',
  plan: [
    {
      step_index: 0,
      agent_id: 'agt-forge',
      agent_codename: 'FORGE',
      scope_mode: 'filter',
      project_ids: ['prj-alpha', 'prj-beta'],
      categories: [],
      tags: ['sample'],
      checklist_override: ['Rollback steps are named'],
      rationale: 'Gated actuator.',
      estimated_cost_usd: 0.04,
      task_count: 2,
      approval_gated_count: 2,
    },
  ],
  batch_ids: [],
  estimated_cost_usd: 0.04,
  actual_cost_usd: 0,
  executive_summary: '',
  brain_note_path: '',
  created_at: 1,
  updated_at: 1,
  completed_at: null,
  batches: [],
};

const running: CosDirective = {
  ...directive,
  id: 'dir-2',
  status: 'executing',
  batch_ids: ['batch-1'],
  batches: [
    {
      id: 'batch-1',
      agent_id: 'agt-recon',
      status: 'running',
      scope_mode: 'all_active',
      task_count: 2,
      approval_gated_count: 0,
      estimated_cost_usd: 0.02,
      actual_cost_usd: 0.01,
      checklist_summary: { pass: 1, warn: 0, fail: 0 },
      thinking: 'Estimated 2 tasks.',
      progress: 0.5,
      counts: { completed: 1, pending_approval: 0, failed: 0, running: 1, cancelled: 0 },
      items: [],
    },
  ],
};

const brief: CosBrief = {
  id: 'brief-1',
  title: 'Executive brief',
  period: 'on_demand',
  summary_markdown: 'Top priorities',
  top_priorities: [
    { rank: 1, priority: 'P0', title: 'Sample outage', project_name: 'Sample Alpha' },
  ],
  decisions_needed: [],
  agent_health: [],
  metrics: {
    checklist_pass: 4,
    checklist_warn: 1,
    checklist_fail: 0,
    spend_usd: 1.5,
    budget_usd: 15,
    cross_project_patterns: [{ category: 'demo', open_findings: 1 }],
  },
  brain_note_path: '',
  created_at: 1,
};

const decisions: CosDecision[] = [
  {
    kind: 'approval',
    title: 'FORGE is waiting for approval',
    detail: 'Gated Argus task. Master CoS will not approve it.',
    task_id: 'task-1',
    agent_codename: 'FORGE',
  },
  {
    kind: 'finding',
    title: 'Sample outage',
    detail: 'Fixture critical signal.',
    priority: 'P0',
  },
];

describe('Master CoS command surface', () => {
  it('is the first item in the shared sidebar, rail, and top bar nav', () => {
    expect(PRIMARY_NAV[0]).toMatchObject({ path: '/cos', label: 'Master CoS' });
    expect(PRIMARY_NAV.map((item) => item.path)).toContain('/argus');
  });

  it('shows the hierarchy, plan, brief, decision queue, and mission progress', () => {
    const html = renderToStaticMarkup(
      <CosBoard
        summary={summary}
        decisions={decisions}
        brief={brief}
        directive={directive}
        directives={[directive, running]}
        draft=""
        onDraft={vi.fn()}
        onSubmit={vi.fn()}
        onDispatch={vi.fn()}
        onGenerate={vi.fn()}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onSynthesize={vi.fn()}
        onCancel={vi.fn()}
        onOpen={vi.fn()}
        onSaveConfig={vi.fn()}
      />,
    );

    expect(html).toContain('Master CoS');
    expect(html).toContain('Chief of Staff');
    expect(html).toContain('Review');
    expect(html).toContain('Monitors');
    expect(html).toContain('Actuators');
    expect(html).toContain('SENTINEL');
    expect(html).toContain('Active batches 1');
    expect(html).toContain('P0 1');
    expect(html).toContain('Thinking process');
    expect(html).toContain('Delegation plan');
    expect(html).toContain('FORGE');
    expect(html).toContain('2 approval-gated');
    expect(html).toContain('Approve &amp; Dispatch');
    expect(html).toContain('Generate Brief');
    expect(html).toContain('Sample outage');
    expect(html).toContain('demo: 1 open findings');
    expect(html).toContain('Checklist health');
    expect(html).toContain('Spend vs budget');
    expect(html).toContain('Decision queue');
    expect(html).toContain('Approve FORGE');
    expect(html).toContain('Reject FORGE');
    expect(html).toContain('Mission tracker');
    expect(html).toContain('Synthesize Final Report');
    expect(html).toContain('aria-valuenow="50"');
    expect(html).toContain('claude-sonnet-4-6');
  });
});
