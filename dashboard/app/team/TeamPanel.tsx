import Link from 'next/link';
import type { JobRow } from './JobList';

export const AGENT_NAMES: Record<string, string> = {
  restock: 'Restock',
  follow_up: 'Follow-up',
  curator: 'Learning Curator',
  learning_curator: 'Learning Curator',
};

export type AgentActionRow = {
  id: number;
  agent: string;
  action: string;
  reason: string;
  result: string;
  created_at: string;
};

type TeamPanelProps = {
  jobs: JobRow[];
  agentActions: AgentActionRow[];
  hasWaitingSupplierOrder: boolean;
  agentsPaused: boolean;
};

type AgentPanelRow = {
  name: string;
  dotClass: string;
  detail: string;
};

function formatTimeHHMM(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat('en-GB', {
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZone: 'Asia/Manila',
  }).format(date);
}

function newestActionFor(actions: AgentActionRow[], agents: string[]): AgentActionRow | null {
  const allowed = new Set(agents);
  let best: AgentActionRow | null = null;
  for (const row of actions) {
    if (!allowed.has(row.agent)) continue;
    if (!best || row.created_at > best.created_at || (row.created_at === best.created_at && row.id > best.id)) {
      best = row;
    }
  }
  return best;
}

function buildRow(
  name: string,
  agents: string[],
  props: TeamPanelProps,
  waitingApproval: boolean,
): AgentPanelRow {
  if (props.agentsPaused) {
    return { name, dotClass: 'bg-[var(--dot-zinc)]', detail: 'Paused' };
  }
  const runningJob = props.jobs.find((job) => agents.includes(job.agent) && job.status === 'running');
  if (runningJob) {
    return { name, dotClass: 'bg-[var(--dot-green)]', detail: runningJob.task };
  }
  if (waitingApproval && props.hasWaitingSupplierOrder) {
    return { name, dotClass: 'bg-[var(--dot-amber)]', detail: 'Waiting for your approval' };
  }
  const latestAction = newestActionFor(props.agentActions, agents);
  if (latestAction) {
    return {
      name,
      dotClass: 'bg-[var(--dot-zinc)]',
      detail: `${latestAction.action} at ${formatTimeHHMM(latestAction.created_at)}`,
    };
  }
  return { name, dotClass: 'bg-[var(--dot-zinc)]', detail: 'Nothing yet' };
}

export function TeamPanel(props: TeamPanelProps) {
  const rows: AgentPanelRow[] = [
    buildRow(AGENT_NAMES.restock, ['restock'], props, true),
    buildRow(AGENT_NAMES.follow_up, ['follow_up'], props, false),
    buildRow(AGENT_NAMES.learning_curator, ['curator', 'learning_curator'], props, false),
  ];

  return (
    <aside
      aria-label="Who's doing what"
      className="min-w-0 rounded-xl border border-border bg-card p-4 lg:rounded-none lg:border-0 lg:border-l lg:bg-transparent lg:p-0 lg:pl-6"
    >
      <h2 className="mb-2 text-sm font-semibold text-foreground">Who&apos;s doing what</h2>
      <div className="divide-y divide-border">
        {rows.map((row) => (
          <div key={row.name} className="py-2.5 first:pt-1 last:pb-1">
            <div className="flex items-center gap-2">
              <span className={`size-2 shrink-0 rounded-full ${row.dotClass}`} aria-hidden="true" />
              <span className="text-sm font-medium text-foreground">{row.name}</span>
            </div>
            <p className="mt-0.5 pl-4 break-words text-xs text-muted-foreground">{row.detail}</p>
          </div>
        ))}
      </div>
      <Link
        href="/activity"
        className="mt-3 inline-block text-[13px] font-medium text-foreground underline underline-offset-3 hover:text-muted-foreground"
      >
        See all activity
      </Link>
    </aside>
  );
}
