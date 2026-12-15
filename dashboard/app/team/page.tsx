import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { LiveRefresh } from '@/components/LiveRefresh';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { getSupabaseConfig, requireUser } from '@/lib/supabase';
import { ChatBox } from './ChatBox';
import { ChatThread, type GoalRow } from './ChatThread';
import type { JobRow } from './JobList';

export const dynamic = 'force-dynamic';

export default async function TeamPage() {
  const { supabase, user } = await requireUser();
  const [goalsRes, jobsRes] = await Promise.all([
    supabase
      .from('goals')
      .select('id, kind, staff_text, suggested_question, picked_items, reply, reply_view, goal_id, created_at, picked_up_at, answered_at, finished_at')
      .order('created_at', { ascending: true })
      .order('id', { ascending: true }),
    supabase
      .from('jobs')
      .select('id, goal_id, agent, task, reason, waits_for, status, result')
      .order('id', { ascending: true }),
  ]);

  const goals = (goalsRes.data ?? []) as GoalRow[];
  const jobsByGoal: Record<number, JobRow[]> = {};
  for (const job of (jobsRes.data ?? []) as JobRow[]) {
    (jobsByGoal[job.goal_id] ??= []).push(job);
  }
  const queryError = goalsRes.error?.message ?? jobsRes.error?.message ?? null;

  return (
    <AppShell email={user.email} active="team" breadcrumb={[{ label: 'Team' }]}>
      <LiveRefresh
        {...getSupabaseConfig()}
        channelName="team"
        subscriptions={[
          { table: 'goals', event: '*' },
          { table: 'jobs', event: '*' },
          { table: 'supplier_orders', event: '*' },
          { table: 'agent_actions', event: '*' },
        ]}
      />
      <div className="mb-4">
        <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">Team</h1>
        <p className="mt-0.5 text-sm text-muted-foreground">
          Talk to the Orchestrator. It plans the work and brings you anything that needs a decision.
        </p>
      </div>
      {queryError && (
        <Alert variant="destructive" className="mb-4">
          <AlertCircle className="h-4 w-4" />
          <AlertDescription>{queryError}</AlertDescription>
        </Alert>
      )}
      <div className="flex min-h-[420px] h-[calc(100dvh-13rem)] flex-col overflow-hidden rounded-xl border border-border bg-card">
        <ChatThread goals={goals} jobsByGoal={jobsByGoal} />
        <ChatBox />
      </div>
    </AppShell>
  );
}
