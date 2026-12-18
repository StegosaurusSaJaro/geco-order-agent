import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { LiveRefresh } from '@/components/LiveRefresh';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { getSupabaseConfig, requireUser } from '@/lib/supabase';
import { ChatBox } from './ChatBox';
import { ChatThread, type GoalRow } from './ChatThread';
import type { JobRow } from './JobList';
import { SuggestedQuestions } from './SuggestedQuestions';
import type { SupplierOrderView } from './SupplierOrderCard';
import { TeamPanel, type AgentActionRow } from './TeamPanel';

type SupplierOrderRow = {
  id: number;
  job_id: number;
  supplier: string | null;
  status: 'waiting' | 'rejected' | 'sent' | 'received';
};

type SupplierOrderLineRow = {
  supplier_order_id: number;
  sku: string;
  pack_size: number;
  drafted_packs: number;
  approved_packs: number | null;
  received_qty: number | string | null;
};

type ProductRow = {
  sku: string;
  name: string;
  cost: number | string | null;
};

function toFiniteOrNull(value: unknown): number | null {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

const TURN_PAGE_SIZE = 30;
const GOAL_COLUMNS =
  'id, kind, staff_text, suggested_question, picked_items, reply, reply_view, goal_id, created_at, picked_up_at, answered_at, finished_at';

function fetchLatestAgentAction(
  supabase: Awaited<ReturnType<typeof requireUser>>['supabase'],
  agents: string[],
) {
  const base = supabase
    .from('agent_actions')
    .select('id, agent, action, reason, result, created_at');
  const filtered = agents.length === 1 ? base.eq('agent', agents[0]) : base.in('agent', agents);
  return filtered
    .order('created_at', { ascending: false })
    .order('id', { ascending: false })
    .limit(1);
}

export const dynamic = 'force-dynamic';

type TeamPageProps = {
  searchParams?: Promise<{ turns?: string }>;
};

export default async function TeamPage({ searchParams }: TeamPageProps) {
  const { supabase, user } = await requireUser();
  const resolvedParams = searchParams ? await searchParams : {};
  const parsedTurns = Number(resolvedParams.turns);
  const turnLimit = Number.isFinite(parsedTurns) && parsedTurns >= TURN_PAGE_SIZE
    ? Math.floor(parsedTurns)
    : TURN_PAGE_SIZE;

  const [goalsRes, jobsRes, ordersRes, linesRes, productsRes, restockActionRes, followUpActionRes, curatorActionRes, settingsRes] = await Promise.all([
    supabase
      .from('goals')
      .select(GOAL_COLUMNS)
      .is('goal_id', null)
      .order('created_at', { ascending: false })
      .order('id', { ascending: false })
      .limit(turnLimit + 1),
    supabase
      .from('jobs')
      .select('id, goal_id, agent, task, reason, waits_for, status, result')
      .order('id', { ascending: true }),
    supabase
      .from('supplier_orders')
      .select('id, job_id, supplier, status')
      .order('id', { ascending: true }),
    supabase
      .from('supplier_order_lines')
      .select('supplier_order_id, sku, pack_size, drafted_packs, approved_packs, received_qty')
      .order('sku', { ascending: true }),
    supabase
      .from('products')
      .select('sku, name, cost')
      .order('sku', { ascending: true }),
    fetchLatestAgentAction(supabase, ['restock']),
    fetchLatestAgentAction(supabase, ['follow_up']),
    fetchLatestAgentAction(supabase, ['curator', 'learning_curator']),
    supabase
      .from('team_settings')
      .select('agents_paused')
      .limit(1),
  ]);

  const rawTopGoals = ((goalsRes.data ?? []) as GoalRow[]).filter((goal) => goal.goal_id === null);
  const hasOlder = rawTopGoals.length > turnLimit;
  const topGoals = hasOlder ? rawTopGoals.slice(0, turnLimit) : rawTopGoals;
  const topGoalIds = topGoals.map((goal) => goal.id);
  const childGoalsRes = topGoalIds.length > 0
    ? await supabase
        .from('goals')
        .select(GOAL_COLUMNS)
        .in('goal_id', topGoalIds)
        .order('created_at', { ascending: true })
        .order('id', { ascending: true })
    : { data: [] as GoalRow[], error: null };
  const topGoalIdSet = new Set(topGoalIds);
  const childGoals = ((childGoalsRes.data ?? []) as GoalRow[]).filter(
    (goal) => goal.goal_id !== null && topGoalIdSet.has(goal.goal_id),
  );
  const goals = [...topGoals, ...childGoals].sort((a, b) => {
    if (a.created_at !== b.created_at) return a.created_at < b.created_at ? -1 : 1;
    return a.id - b.id;
  });
  const olderHref = `/team?turns=${turnLimit + TURN_PAGE_SIZE}`;
  const jobs = (jobsRes.data ?? []) as JobRow[];
  const orders = (ordersRes.data ?? []) as SupplierOrderRow[];
  const agentActions = [
    ...((restockActionRes.data ?? []) as AgentActionRow[]),
    ...((followUpActionRes.data ?? []) as AgentActionRow[]),
    ...((curatorActionRes.data ?? []) as AgentActionRow[]),
  ];
  const agentsPaused = Boolean((settingsRes.data as Array<{ agents_paused?: boolean }> | null)?.[0]?.agents_paused);
  const hasWaitingSupplierOrder = orders.some((order) => order.status === 'waiting');
  const hasUnfinishedJobs = jobs.some((job) => job.status === 'queued' || job.status === 'running');
  const jobsByGoal: Record<number, JobRow[]> = {};
  const jobById = new Map<number, JobRow>();
  for (const job of jobs) {
    (jobsByGoal[job.goal_id] ??= []).push(job);
    jobById.set(job.id, job);
  }

  const productBySku = new Map<string, ProductRow>();
  for (const product of (productsRes.data ?? []) as ProductRow[]) {
    productBySku.set(product.sku, product);
  }

  const linesByOrder = new Map<number, SupplierOrderLineRow[]>();
  for (const line of (linesRes.data ?? []) as SupplierOrderLineRow[]) {
    const bucket = linesByOrder.get(line.supplier_order_id) ?? [];
    bucket.push(line);
    linesByOrder.set(line.supplier_order_id, bucket);
  }

  const ordersByGoal: Record<number, SupplierOrderView[]> = {};
  for (const order of (ordersRes.data ?? []) as SupplierOrderRow[]) {
    const job = jobById.get(order.job_id);
    if (!job) continue;
    const jobResult = job.result && typeof job.result === 'object' ? (job.result as Record<string, unknown>) : null;
    const rawLines = linesByOrder.get(order.id) ?? [];
    const lines = rawLines.map((line) => {
      const product = productBySku.get(line.sku);
      const matchesJobSku = jobResult !== null && jobResult.sku === line.sku;
      return {
        sku: line.sku,
        name: product?.name ?? line.sku,
        cost: toFiniteOrNull(product?.cost),
        packSize: line.pack_size,
        draftedPacks: line.drafted_packs,
        approvedPacks: line.approved_packs,
        receivedQty: toFiniteOrNull(line.received_qty),
        expectedSales: matchesJobSku ? toFiniteOrNull(jobResult.expected_sales) : null,
        stockQty: matchesJobSku ? toFiniteOrNull(jobResult.stock_qty) : null,
        onTheWayQty: matchesJobSku ? toFiniteOrNull(jobResult.on_the_way_qty) : null,
      };
    });
    (ordersByGoal[job.goal_id] ??= []).push({ id: order.id, jobId: order.job_id, supplier: order.supplier, status: order.status, lines });
  }

  const queryError =
    goalsRes.error?.message ??
    childGoalsRes.error?.message ??
    jobsRes.error?.message ??
    ordersRes.error?.message ??
    linesRes.error?.message ??
    productsRes.error?.message ??
    restockActionRes.error?.message ??
    followUpActionRes.error?.message ??
    curatorActionRes.error?.message ??
    settingsRes.error?.message ??
    null;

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
          { table: 'team_settings', event: '*' },
          { table: 'change_cards', event: '*' },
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
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_248px] lg:items-start">
        <div className="flex min-h-[420px] h-[calc(100dvh-13rem)] min-w-0 flex-col overflow-hidden rounded-xl border border-border bg-card">
          <ChatThread
            goals={goals}
            jobsByGoal={jobsByGoal}
            ordersByGoal={ordersByGoal}
            hasOlder={hasOlder}
            olderHref={olderHref}
            agentsPaused={agentsPaused}
          />
          <SuggestedQuestions
            hasWaitingSupplierOrder={hasWaitingSupplierOrder}
            hasUnfinishedJobs={hasUnfinishedJobs}
          />
          <ChatBox agentsPaused={agentsPaused} />
        </div>
        <TeamPanel
          jobs={jobs}
          agentActions={agentActions}
          hasWaitingSupplierOrder={hasWaitingSupplierOrder}
          agentsPaused={agentsPaused}
        />
      </div>
    </AppShell>
  );
}
