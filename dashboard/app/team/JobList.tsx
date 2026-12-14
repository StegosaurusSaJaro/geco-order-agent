import { Badge } from '@/components/ui/badge';

export type JobRow = {
  id: number;
  goal_id: number;
  agent: string;
  task: string;
  reason: string;
  waits_for: number | null;
  status: 'queued' | 'running' | 'completed' | 'failed';
  result: unknown;
};

const STATUS_STYLES: Record<JobRow['status'], { label: string; dotClass: string }> = {
  queued: { label: 'Queued', dotClass: 'bg-[var(--dot-zinc)]' },
  running: { label: 'Running', dotClass: 'bg-[var(--dot-amber)]' },
  completed: { label: 'Completed', dotClass: 'bg-[var(--dot-green)]' },
  failed: { label: 'Failed', dotClass: 'bg-[var(--dot-red)]' },
};

export function JobList({ jobs }: { jobs: JobRow[] }) {
  if (jobs.length === 0) return null;
  return (
    <div className="mt-2 divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
      {jobs.map((job) => {
        const statusInfo = STATUS_STYLES[job.status];
        return (
          <div key={job.id} className="flex items-start justify-between gap-3 px-3 py-2.5">
            <div className="min-w-0 flex-1">
              <p className="break-words text-sm font-medium text-foreground">{job.task}</p>
              <p className="break-words text-xs text-muted-foreground">{job.agent} · {job.reason}</p>
            </div>
            <Badge variant="outline" className="shrink-0">
              <span className={`size-1.5 rounded-full ${statusInfo.dotClass}`} aria-hidden="true" />
              <span>{statusInfo.label}</span>
            </Badge>
          </div>
        );
      })}
    </div>
  );
}
