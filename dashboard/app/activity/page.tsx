import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { LiveRefresh } from '@/components/LiveRefresh';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { Pagination } from '@/components/Pagination';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { formatDateTime } from '@/lib/format';
import { LIST_PAGE_SIZE } from '@/lib/list-page-size';
import { pageWindow, parsePage } from '@/lib/pagination';
import { getSupabaseConfig, requireUser } from '@/lib/supabase';
import { cn } from '@/lib/utils';
import { AGENT_NAMES } from '../team/TeamPanel';
import { PauseSwitch } from './PauseSwitch';

export const dynamic = 'force-dynamic';

type AgentActionRow = {
  id: number;
  agent: string;
  action: string;
  reason: string;
  result: string;
  created_at: string;
};

export default async function ActivityPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { supabase, user } = await requireUser();
  const requestedPage = parsePage(await searchParams);

  const [settingsRes, countRes] = await Promise.all([
    supabase.from('team_settings').select('agents_paused').limit(1),
    supabase.from('agent_actions').select('id', { count: 'exact', head: true }),
  ]);
  const fetchActions = (page = 1) =>
    supabase
      .from('agent_actions')
      .select('id, agent, action, reason, result, created_at')
      .order('created_at', { ascending: false })
      .order('id', { ascending: false })
      .range((page - 1) * LIST_PAGE_SIZE, page * LIST_PAGE_SIZE - 1);
  let pages = pageWindow(requestedPage, countRes.count ?? 0, LIST_PAGE_SIZE);
  let actionsRes = countRes.error
    ? {
        data: null,
        error: {
          ...countRes.error,
          message: countRes.error.message || 'Could not load the activity list. Reload the page to try again.',
        },
      }
    : await fetchActions(pages.page);
  if (actionsRes.error?.code === 'PGRST103') {
    const recountRes = await supabase
      .from('agent_actions')
      .select('id', { count: 'exact', head: true });
    pages = pageWindow(requestedPage, recountRes.count ?? 0, LIST_PAGE_SIZE);
    actionsRes = recountRes.error
      ? {
        data: null,
        error: {
          ...recountRes.error,
          message: recountRes.error.message || 'Could not load the activity list. Reload the page to try again.',
        },
      }
      : await fetchActions(pages.page);
  }

  const settingsRow = (settingsRes.data as Array<{ agents_paused?: boolean }> | null)?.[0];
  const settingsOk = !settingsRes.error && settingsRow != null;
  const agentsPaused = Boolean(settingsRow?.agents_paused);
  const actionsError = actionsRes.error?.message ?? null;
  const actions = (actionsRes.data ?? []) as AgentActionRow[];

  return (
    <AppShell email={user.email} active="activity" breadcrumb={[{ label: 'Activity' }]}>
      <LiveRefresh
        {...getSupabaseConfig()}
        channelName="activity"
        subscriptions={[
          { table: 'team_settings', event: 'UPDATE' },
          { table: 'agent_actions', event: 'INSERT' },
        ]}
      />
      <div>
        <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">Activity</h1>
        <p className="mt-0.5 text-sm text-muted-foreground">What each agent did, and why.</p>
      </div>

      {settingsOk ? (
        <Card className="py-0 gap-0">
          <div className="flex items-center justify-between gap-4 px-4 py-3.5">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span
                  aria-hidden="true"
                  className={cn(
                    'size-2 shrink-0 rounded-full',
                    agentsPaused ? 'bg-[var(--dot-zinc)]' : 'bg-[var(--dot-green)]',
                  )}
                />
                <strong className="text-sm font-semibold text-foreground">
                  {agentsPaused ? 'All agents are paused' : 'Agents are working'}
                </strong>
              </div>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {agentsPaused
                  ? 'No new jobs or follow-ups will start. Buyers can still order.'
                  : 'Pausing stops new jobs and follow-ups. Buyers can still order.'}
              </p>
            </div>
            <PauseSwitch paused={agentsPaused} />
          </div>
        </Card>
      ) : (
        <Alert variant="destructive">
          <AlertCircle className="size-4" />
          <AlertDescription>
            Could not read whether agents are paused. Reload the page before changing it.
          </AlertDescription>
        </Alert>
      )}

      {actionsError ? (
        <Alert variant="destructive">
          <AlertCircle className="size-4" />
          <AlertDescription>{actionsError}</AlertDescription>
        </Alert>
      ) : (
        <Card className="py-0 gap-0 overflow-hidden">
          <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
            <CardTitle className="text-[13.5px] font-semibold">Latest</CardTitle>
            <span className="text-xs text-muted-foreground tabular-nums">Newest first</span>
          </CardHeader>

          {actions.length === 0 ? (
            <div className="px-4 py-10 text-center text-sm text-muted-foreground">
              No agent activity yet.
            </div>
          ) : (
            <Table>
              <TableHeader className="bg-sidebar">
                <TableRow className="hover:bg-transparent">
                  <TableHead className="px-4 text-xs font-medium text-muted-foreground">Time</TableHead>
                  <TableHead className="px-4 text-xs font-medium text-muted-foreground">Who</TableHead>
                  <TableHead className="px-4 text-xs font-medium text-muted-foreground">
                    What and why
                  </TableHead>
                  <TableHead className="px-4 text-xs font-medium text-muted-foreground">Result</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {actions.map((row) => (
                  <TableRow key={row.id} className="hover:bg-sidebar/70">
                    <TableCell className="px-4 py-3 font-mono text-xs text-muted-foreground whitespace-nowrap tabular-nums">
                      {formatDateTime(row.created_at)}
                    </TableCell>
                    <TableCell className="px-4 py-3 font-medium text-foreground whitespace-nowrap">
                      {AGENT_NAMES[row.agent] ?? row.agent}
                    </TableCell>
                    <TableCell className="px-4 py-3 whitespace-normal">
                      <div className="text-sm text-foreground">{row.action}</div>
                      <div className="mt-0.5 text-xs text-muted-foreground">{row.reason}</div>
                    </TableCell>
                    <TableCell className="px-4 py-3">
                      <Badge variant="outline">{row.result}</Badge>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
          <Pagination pages={pages} basePath="/activity" itemLabel="actions" />
        </Card>
      )}
    </AppShell>
  );
}
