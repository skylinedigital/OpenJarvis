import type { ArgusAgent } from '../../lib/api';

/** Theme Studio tokens when present, otherwise the existing Argus palette. */
export const oj = {
  surface: 'var(--oj-surface, var(--color-surface))',
  border: 'var(--oj-border, var(--color-border))',
  text: 'var(--oj-text, var(--color-text))',
  textSecondary: 'var(--oj-text-secondary, var(--color-text-secondary))',
  textTertiary: 'var(--oj-text-tertiary, var(--color-text-tertiary))',
  accent: 'var(--oj-accent, var(--color-accent))',
  accentSubtle: 'var(--oj-accent-subtle, var(--color-accent-subtle))',
  bg: 'var(--oj-bg, var(--color-bg))',
  bgSecondary: 'var(--oj-bg-secondary, var(--color-bg-secondary))',
  bgTertiary: 'var(--oj-bg-tertiary, var(--color-bg-tertiary))',
  warning: 'var(--oj-warning, var(--color-warning))',
  error: 'var(--oj-error, var(--color-error))',
  success: 'var(--oj-success, var(--color-success))',
  onAccent: 'var(--oj-on-accent, var(--color-on-accent, white))',
};

const CORE_MONITOR_SLUGS = [
  'sentinel',
  'recon',
  'scout',
  'auditor',
  'observer',
  'analyst',
];

export function coreMonitorIds(agents: ArgusAgent[]): string[] {
  const preferred = agents.filter(
    (agent) => CORE_MONITOR_SLUGS.includes(agent.slug) && !agent.requires_approval,
  );
  const fillers = agents.filter(
    (agent) => !agent.requires_approval && !preferred.some((item) => item.id === agent.id),
  );
  return [...preferred, ...fillers].slice(0, 6).map((agent) => agent.id);
}

export function money(value: number): string {
  return `$${value.toFixed(2)}`;
}
