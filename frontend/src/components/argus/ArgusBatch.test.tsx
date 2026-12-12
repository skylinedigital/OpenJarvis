import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { ArgusAgent, ArgusBatchEstimate, ArgusTaskTrace } from '../../lib/api';
import { BatchBoard } from './BatchBoard';
import { BatchLauncher } from './BatchLauncher';
import { ThinkingInspector } from './ThinkingInspector';
import { coreMonitorIds } from './tokens';

function agent(partial: Partial<ArgusAgent> & Pick<ArgusAgent, 'id' | 'slug' | 'name' | 'requires_approval'>): ArgusAgent {
  return {
    role: 'Monitor',
    system_prompt: '',
    glyph: 'A',
    color: '#335577',
    domain: 'sample',
    default_interval_ms: 0,
    cron_expr: '',
    primary_model: 'gemini-3.1-flash-lite',
    fallback_model: 'openrouter/auto',
    max_daily_spend_usd: 1,
    consecutive_failure_limit: 3,
    consecutive_failures: 0,
    is_enabled: true,
    status: 'idle',
    last_run_at: null,
    notes: '',
    ...partial,
  };
}

const estimate: ArgusBatchEstimate = {
  agents: [],
  projects: [],
  agent_count: 2,
  project_count: 1,
  matched_task_count: 2,
  task_count: 2,
  approval_gated_count: 1,
  estimated_cost_usd: 0.04,
  today_spend_usd: 1,
  global_daily_budget_usd: 15,
  remaining_daily_budget_usd: 14,
  truncated: false,
  max_tasks: 50,
  scope: { mode: 'all_active', project_ids: [], categories: [], tags: [] },
};

describe('Argus batch launcher and thinking inspector', () => {
  it('offers scope modes, approval badges, and the live estimate', () => {
    const html = renderToStaticMarkup(
      <BatchLauncher
        agents={[
          agent({ id: 'a1', slug: 'sentinel', name: 'Sample Sentinel', requires_approval: false }),
          agent({ id: 'a2', slug: 'forge', name: 'Sample Forge', requires_approval: true }),
        ]}
        projects={[{
          id: 'p1',
          slug: 'sample-live',
          name: 'Sample Live',
          category: 'live-site',
          description: '',
          url: '',
          health_score: null,
          is_active: true,
          notes: '',
          tags: ['fintech', 'saas'],
        }]}
        templates={[{
          id: 'security',
          label: 'Security / Compliance',
          items: [{ id: 'sec-1', label: 'Access control matches the stated policy', category: 'security', required: true }],
        }]}
        estimate={estimate}
        onEstimate={vi.fn()}
        onLaunch={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    expect(html).toContain('All active projects');
    expect(html).toContain('Selected projects');
    expect(html).toContain('Assigned projects');
    expect(html).toContain('Filter by category or tag');
    expect(html).toContain('Needs approval');
    expect(html).toContain('Core 6 monitors');
    expect(html).toContain('2 agents × 1 projects = 2 tasks');
    expect(html).toContain('$0.04');
    expect(html).toContain('$14.00 left of $15.00');
    expect(html).toContain('1 need approval');
    expect(html).toContain('Run batch');
  });

  it('selects ungated monitors for the core set', () => {
    const ids = coreMonitorIds([
      agent({ id: 'forge', slug: 'forge', name: 'Forge', requires_approval: true }),
      agent({ id: 'sentinel', slug: 'sentinel', name: 'Sentinel', requires_approval: false }),
      agent({ id: 'recon', slug: 'recon', name: 'Recon', requires_approval: false }),
    ]);
    expect(ids).toEqual(['sentinel', 'recon']);
  });

  it('renders the thinking timeline, checklist pills, and findings', () => {
    const trace: ArgusTaskTrace = {
      task: {
        id: 'task-1',
        agent_id: 'a1',
        project_id: 'p1',
        prompt: '',
        status: 'completed',
        requires_approval: false,
        model_used: 'gemini-3.1-flash-lite',
        provider_used: 'google',
        fallback_used: false,
        output_text: 'raw fixture output',
        error_text: '',
        input_tokens: 10,
        output_tokens: 10,
        estimated_cost_usd: 0.01,
        thinking_summary: 'One issue needs a person.',
        created_at: 1,
        started_at: 1,
        completed_at: 2,
      },
      thinking_steps: [
        { id: 's1', task_id: 'task-1', batch_id: null, step_index: 0, phase: 'plan', title: 'Read the venture', reasoning: 'Start from the brief.', status: 'completed', duration_ms: 0, created_at: 1 },
        { id: 's2', task_id: 'task-1', batch_id: null, step_index: 1, phase: 'checklist', title: 'Score items', reasoning: 'The status item passes.', status: 'warn', duration_ms: 0, created_at: 1 },
        { id: 's3', task_id: 'task-1', batch_id: null, step_index: 2, phase: 'verify', title: 'Check evidence', reasoning: 'The page is named.', status: 'completed', duration_ms: 0, created_at: 1 },
        { id: 's4', task_id: 'task-1', batch_id: null, step_index: 3, phase: 'synthesize', title: 'Summarize', reasoning: 'One priority issue.', status: 'completed', duration_ms: 4, created_at: 1 },
      ],
      checklist_results: [
        { id: 'r1', task_id: 'task-1', batch_id: null, item_id: 'c1', label: 'Status is current', status: 'pass', evidence: 'Fresh.', recommendation: '', created_at: 1 },
        { id: 'r2', task_id: 'task-1', batch_id: null, item_id: 'c2', label: 'Risks are named', status: 'warn', evidence: '', recommendation: 'Name an owner.', created_at: 1 },
        { id: 'r3', task_id: 'task-1', batch_id: null, item_id: 'c3', label: 'Secrets stay private', status: 'fail', evidence: 'A token was echoed.', recommendation: 'Remove it.', created_at: 1 },
        { id: 'r4', task_id: 'task-1', batch_id: null, item_id: 'c4', label: 'Follow-up exists', status: 'pending', evidence: '', recommendation: '', created_at: 1 },
      ],
      findings: [{
        id: 'f1',
        agent_id: 'a1',
        project_id: 'p1',
        task_id: 'task-1',
        priority: 'P0',
        title: 'Token echoed',
        summary: 'Remove the token from the output.',
        status: 'open',
        created_at: 1,
        updated_at: 1,
      }],
    };
    const html = renderToStaticMarkup(
      <ThinkingInspector trace={trace} onClose={vi.fn()} />,
    );
    expect(html).toContain('Plan');
    expect(html).toContain('Checklist');
    expect(html).toContain('Verify');
    expect(html).toContain('Synthesize');
    expect(html).toContain('Start from the brief.');
    expect(html).toContain('PASS');
    expect(html).toContain('WARN');
    expect(html).toContain('FAIL');
    expect(html).toContain('PENDING');
    expect(html).toContain('P0');
    expect(html).toContain('Token echoed');
    expect(html).toContain('Raw output');
  });

  it('shows batch progress and a cancel control while running', () => {
    const html = renderToStaticMarkup(
      <BatchBoard
        batches={[{
          id: 'b1',
          name: 'Morning pass',
          status: 'running',
          scope: { mode: 'all_active', project_ids: [], categories: [], tags: [] },
          agent_ids: ['a1'],
          custom_checklist: null,
          total_tasks: 4,
          completed_tasks: 1,
          failed_tasks: 0,
          pending_approval_tasks: 1,
          skipped_tasks: 0,
          estimated_cost_usd: 0.2,
          actual_cost_usd: 0.05,
          max_concurrency: 2,
          created_at: 1,
          started_at: 1,
          completed_at: null,
          error: '',
          checklist_summary: { pass: 2, warn: 1, fail: 0, pending: 1 },
        }]}
        onCancel={vi.fn()}
        onOpenTask={vi.fn()}
      />,
    );
    expect(html).toContain('Morning pass');
    expect(html).toContain('running');
    expect(html).toContain('1/4 done');
    expect(html).toContain('Cancel');
    expect(html).toContain('pass 2');
  });
});
