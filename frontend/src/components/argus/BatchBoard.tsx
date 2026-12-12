import type { ArgusBatch } from '../../lib/api';
import { money, oj } from './tokens';

const ACTIVE = new Set(['queued', 'running']);

export function BatchBoard({
  batches,
  busy,
  onCancel,
  onOpenTask,
}: {
  batches: ArgusBatch[];
  busy?: boolean;
  onCancel: (batchId: string) => void;
  onOpenTask: (taskId: string) => void;
}) {
  if (batches.length === 0) {
    return (
      <div
        className="rounded-xl px-4 py-8 text-center text-sm"
        style={{ color: oj.textTertiary, border: `1px dashed ${oj.border}` }}
      >
        No batches yet.
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-3">
      {batches.map((batch) => (
        <article
          key={batch.id}
          className="rounded-xl p-4"
          style={{ background: oj.surface, border: `1px solid ${oj.border}` }}
        >
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <div className="text-sm font-medium" style={{ color: oj.text }}>
                {batch.name || 'Argus batch'}
              </div>
              <div className="text-xs mt-1" style={{ color: oj.textSecondary }}>
                {batch.status.replace(/_/g, ' ')}
                {' · '}
                {batch.completed_tasks}/{batch.total_tasks} done
                {' · '}
                {batch.pending_approval_tasks} pending approval
                {' · '}
                {batch.failed_tasks} failed
                {' · '}
                {batch.skipped_tasks} skipped
                {' · '}
                {money(batch.actual_cost_usd)} spent
              </div>
            </div>
            {ACTIVE.has(batch.status) && (
              <button
                type="button"
                disabled={busy}
                onClick={() => onCancel(batch.id)}
                className="text-xs px-2 py-1 rounded-lg cursor-pointer"
                style={{ border: `1px solid ${oj.border}`, color: oj.error }}
              >
                Cancel
              </button>
            )}
          </div>
          {batch.error && (
            <p className="text-xs mt-2" style={{ color: oj.warning }}>{batch.error}</p>
          )}
          {batch.checklist_summary && (
            <p className="text-[11px] mt-2" style={{ color: oj.textTertiary }}>
              Checklist pass {batch.checklist_summary.pass}
              {' · '}warn {batch.checklist_summary.warn}
              {' · '}fail {batch.checklist_summary.fail}
              {' · '}pending {batch.checklist_summary.pending}
            </p>
          )}
          {batch.tasks && batch.tasks.length > 0 && (
            <div className="flex flex-col gap-1 mt-3">
              {batch.tasks.map((task) => (
                <button
                  key={task.id}
                  type="button"
                  onClick={() => onOpenTask(task.id)}
                  className="text-left text-xs px-2 py-1.5 rounded-lg cursor-pointer"
                  style={{ background: oj.bgSecondary, color: oj.text }}
                >
                  {task.status.replace(/_/g, ' ')}
                  {task.thinking_summary ? ` · ${task.thinking_summary}` : ''}
                </button>
              ))}
            </div>
          )}
        </article>
      ))}
    </div>
  );
}
