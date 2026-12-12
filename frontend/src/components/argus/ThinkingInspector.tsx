import { useState } from 'react';
import { X } from 'lucide-react';
import type { ArgusTaskTrace } from '../../lib/api';
import { oj } from './tokens';

const PHASE_LABEL: Record<string, string> = {
  plan: 'Plan',
  checklist: 'Checklist',
  verify: 'Verify',
  synthesize: 'Synthesize',
  findings: 'Findings',
};

function pillColor(status: string): string {
  if (status === 'pass' || status === 'completed') return oj.success;
  if (status === 'warn') return oj.warning;
  if (status === 'fail' || status === 'failed') return oj.error;
  return oj.textTertiary;
}

export function ThinkingInspector({
  trace,
  onClose,
}: {
  trace: ArgusTaskTrace;
  onClose: () => void;
}) {
  const [open, setOpen] = useState<Record<number, boolean>>(() => (
    Object.fromEntries(trace.thinking_steps.map((step) => [step.step_index, true]))
  ));
  const [raw, setRaw] = useState(false);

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
        aria-labelledby="argus-trace-title"
        className="w-full max-w-3xl rounded-2xl p-5 flex flex-col gap-4"
        style={{ background: oj.surface, border: `1px solid ${oj.border}`, color: oj.text }}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="argus-trace-title" className="text-base font-semibold">Thinking process</h2>
            <p className="text-xs mt-1" style={{ color: oj.textSecondary }}>
              {trace.task.status.replace(/_/g, ' ')}
              {trace.task.thinking_summary ? ` · ${trace.task.thinking_summary}` : ''}
            </p>
          </div>
          <button type="button" aria-label="Close thinking inspector" onClick={onClose} className="cursor-pointer">
            <X size={16} />
          </button>
        </div>

        <ol className="flex flex-col gap-2">
          {trace.thinking_steps.map((step, index) => {
            const expanded = open[step.step_index] !== false && open[index] !== false;
            const shown = open[step.step_index] ?? open[index] ?? true;
            return (
              <li
                key={step.id || `${step.phase}-${index}`}
                className="rounded-xl px-3 py-2"
                style={{ background: oj.bgSecondary, border: `1px solid ${oj.border}` }}
              >
                <button
                  type="button"
                  className="w-full flex items-center justify-between gap-2 text-left cursor-pointer"
                  aria-expanded={shown}
                  onClick={() => setOpen((current) => ({ ...current, [step.step_index]: !shown, [index]: !shown }))}
                >
                  <span className="text-sm">
                    <span className="mr-2 text-xs" style={{ color: oj.textTertiary }}>{index + 1}</span>
                    {PHASE_LABEL[step.phase] || step.phase}
                    <span className="ml-2" style={{ color: oj.textSecondary }}>{step.title}</span>
                  </span>
                  <span className="text-[10px] uppercase tracking-wide" style={{ color: pillColor(step.status) }}>
                    {step.status}
                  </span>
                </button>
                {shown && expanded && (
                  <p className="text-sm mt-2 whitespace-pre-wrap" style={{ color: oj.textSecondary }}>
                    {step.reasoning || 'No reasoning recorded.'}
                  </p>
                )}
              </li>
            );
          })}
        </ol>

        <section>
          <h3 className="text-[11px] uppercase tracking-wide mb-2" style={{ color: oj.textTertiary }}>
            Checklist verification
          </h3>
          <div className="grid gap-2">
            {trace.checklist_results.map((item) => (
              <article
                key={item.id || item.item_id}
                className="rounded-xl px-3 py-2"
                style={{ border: `1px solid ${oj.border}` }}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm">{item.label}</span>
                  <span className="text-[10px] uppercase tracking-wide" style={{ color: pillColor(item.status) }}>
                    {item.status.toUpperCase()}
                  </span>
                </div>
                {item.evidence && (
                  <p className="text-xs mt-1" style={{ color: oj.textSecondary }}>{item.evidence}</p>
                )}
                {item.recommendation && (
                  <p className="text-xs mt-1" style={{ color: oj.text }}>{item.recommendation}</p>
                )}
              </article>
            ))}
          </div>
        </section>

        <section>
          <div className="flex items-center justify-between gap-2 mb-2">
            <h3 className="text-[11px] uppercase tracking-wide" style={{ color: oj.textTertiary }}>
              Findings
            </h3>
            <button
              type="button"
              className="text-xs cursor-pointer"
              style={{ color: oj.accent }}
              onClick={() => setRaw((current) => !current)}
            >
              {raw ? 'Hide raw output' : 'Raw output'}
            </button>
          </div>
          <div className="flex flex-col gap-2">
            {trace.findings.length === 0 && (
              <p className="text-sm" style={{ color: oj.textTertiary }}>No findings extracted.</p>
            )}
            {trace.findings.map((finding) => (
              <article key={finding.id} className="text-sm">
                <span style={{ color: pillColor(finding.priority === 'P0' ? 'fail' : finding.priority === 'P1' ? 'warn' : 'pass') }}>
                  {finding.priority}
                </span>
                <span className="ml-2">{finding.title}</span>
                <p className="text-xs mt-1" style={{ color: oj.textSecondary }}>{finding.summary}</p>
              </article>
            ))}
          </div>
          {raw && (
            <pre
              className="mt-3 text-xs whitespace-pre-wrap rounded-xl p-3"
              style={{ background: oj.bgSecondary, color: oj.textSecondary }}
            >
              {trace.task.output_text || trace.task.error_text || 'No output yet.'}
            </pre>
          )}
        </section>
      </div>
    </div>
  );
}
