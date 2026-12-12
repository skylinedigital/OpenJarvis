import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { ArgusHud } from './ArgusPage';
import type { ArgusSummary } from '../lib/api';

const summary: ArgusSummary = {
  agents: 3,
  active_ventures: 2,
  assignments: 4,
  open_findings: { P0: 1, P1: 2, P2: 3 },
  pending_approvals: 1,
  today_spend_usd: 1.25,
  global_daily_budget_usd: 15,
  autonomy_enabled: false,
};

describe('Argus control plane HUD', () => {
  it('shows the kill switch off, spend against budget, findings, and approvals', () => {
    const onToggle = vi.fn();
    const html = renderToStaticMarkup(
      <ArgusHud summary={summary} onToggle={onToggle} />,
    );

    expect(html).toContain('Autonomy kill switch');
    expect(html).toContain('OFF');
    expect(html).toContain('Scheduled ticks are idle');
    expect(html).toContain('$1.25 / $15.00');
    expect(html).toContain('P0 1 · P1 2 · P2 3');
    expect(html).toContain('>1<');
    expect(html).not.toContain('Scheduled agents may dispatch');
  });

  it('shows autonomy on when the operator has enabled it', () => {
    const html = renderToStaticMarkup(
      <ArgusHud
        summary={{ ...summary, autonomy_enabled: true }}
        onToggle={vi.fn()}
      />,
    );

    expect(html).toContain('ON');
    expect(html).toContain('Scheduled agents may dispatch');
  });
});
