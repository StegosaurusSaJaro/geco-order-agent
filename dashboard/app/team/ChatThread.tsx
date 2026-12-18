'use client';

import { useEffect, useRef, useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Bot } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { formatDateTime } from '@/lib/format';
import { PauseSwitch } from '../activity/PauseSwitch';
import { getChangeCardStatusesAction, type ChangeCardStatusEntry } from './actions';
import { ChangeCard, type ChangeCardView } from './ChangeCard';
import { PlanCard, type ReplyView } from './PlanCard';
import { PageLinks, type PageLink } from './PageLinks';
import { JobList, type JobRow } from './JobList';
import { SupplierOrderCard, type SupplierOrderView } from './SupplierOrderCard';

export type GoalRow = {
  id: number;
  kind: 'question' | 'goal' | 'opening' | 'supplier_order' | 'finished';
  staff_text: string | null;
  suggested_question: string | null;
  picked_items: string[] | null;
  reply: string | null;
  reply_view: (ReplyView & { links?: PageLink[]; cards?: ChangeCardView[] }) | null;
  goal_id: number | null;
  created_at: string;
  picked_up_at: string | null;
  answered_at: string | null;
  finished_at: string | null;
};

type ChatThreadProps = {
  goals: GoalRow[];
  jobsByGoal: Record<number, JobRow[]>;
  ordersByGoal?: Record<number, SupplierOrderView[]>;
  hasOlder?: boolean;
  olderHref?: string;
  agentsPaused?: boolean;
};

const NEAR_BOTTOM_PX = 80;
const CARD_STATUS_TIMEOUT_MS = 5000;

function isPlanStarted(goals: GoalRow[], index: number): boolean {
  const goal = goals[index];
  if (goal.kind !== 'question' || !goal.reply_view?.items?.length) {
    return false;
  }
  const planItemTexts = new Set(goal.reply_view.items.map((item) => item.item));
  return goals.slice(index + 1).some(
    (later) =>
      later.kind === 'goal' &&
      Array.isArray(later.picked_items) &&
      later.picked_items.length > 0 &&
      later.picked_items.every((picked) => planItemTexts.has(picked)),
  );
}

function renderStatusBadge(goal: GoalRow, jobCount: number) {
  if (goal.kind === 'finished') {
    return <Badge variant="outline">Finished</Badge>;
  }
  if (goal.kind === 'opening') {
    return jobCount > 0 ? <Badge variant="outline">Work started</Badge> : null;
  }
  if (!goal.reply && !goal.reply_view && jobCount === 0) {
    return <Badge variant="outline">Working</Badge>;
  }
  if ((goal.reply_view?.cards?.length ?? 0) > 0) {
    return null;
  }
  if (goal.reply_view?.advice_only === true) {
    return <Badge variant="outline">Advice only</Badge>;
  }
  if (goal.kind === 'goal' || goal.reply_view?.advice_only === false || jobCount > 0) {
    if (jobCount > 0 || (goal.reply_view?.items?.length ?? 0) > 0) {
      return <Badge variant="outline">Work started</Badge>;
    }
    return <Badge variant="outline">No work started</Badge>;
  }
  return null;
}

export function ChatThread({
  goals,
  jobsByGoal,
  ordersByGoal = {},
  hasOlder = false,
  olderHref,
  agentsPaused = false,
}: ChatThreadProps) {
  const router = useRouter();
  const [loadingOlder, startOlderTransition] = useTransition();
  const [cardStatuses, setCardStatuses] = useState<Record<number, ChangeCardStatusEntry>>({});
  const [statusState, setStatusState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [refreshTick, setRefreshTick] = useState(0);
  const scrollRef = useRef<HTMLDivElement>(null);
  const mountedRef = useRef(false);
  const nearBottomRef = useRef(true);
  const prevLengthRef = useRef(0);

  const cardIds = goals.flatMap((goal) => (goal.reply_view?.cards ?? []).map((card) => card.id));
  const cardIdsKey = cardIds.join(',');

  useEffect(() => {
    const onLiveRefresh = () => setRefreshTick((t) => t + 1);
    window.addEventListener('geco:live-refresh', onLiveRefresh);
    return () => window.removeEventListener('geco:live-refresh', onLiveRefresh);
  }, []);

  useEffect(() => {
    if (cardIds.length === 0) {
      setCardStatuses({});
      setStatusState('ready');
      return;
    }
    let cancelled = false;
    if (refreshTick === 0) {
      setStatusState('loading');
    }
    const timer = setTimeout(() => {
      if (cancelled) return;
      cancelled = true;
      setStatusState('error');
    }, CARD_STATUS_TIMEOUT_MS);
    getChangeCardStatusesAction(cardIds)
      .then((res) => {
        if (cancelled) return;
        clearTimeout(timer);
        if (res.ok) {
          setCardStatuses(res.statuses);
          setStatusState('ready');
        } else {
          setStatusState('error');
        }
      })
      .catch(() => {
        if (cancelled) return;
        clearTimeout(timer);
        setStatusState('error');
      });
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [cardIdsKey, refreshTick]);

  const latestGoal = goals[goals.length - 1];
  const latestJobCount = latestGoal ? (jobsByGoal[latestGoal.id]?.length ?? 0) : 0;
  const latestSignature = latestGoal
    ? `${latestGoal.id}:${latestGoal.reply ?? ''}:${latestGoal.answered_at ?? ''}:${latestGoal.finished_at ?? ''}:${latestGoal.reply_view ? 1 : 0}:${latestJobCount}`
    : '';

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (!mountedRef.current) {
      mountedRef.current = true;
      el.scrollTop = el.scrollHeight;
      prevLengthRef.current = goals.length;
      return;
    }
    if ((goals.length > prevLengthRef.current || nearBottomRef.current) && nearBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    }
    prevLengthRef.current = goals.length;
  }, [goals.length, latestSignature]);

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    nearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
  };

  const pausedBanner = agentsPaused ? (
    <div
      role="status"
      className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted px-4 py-2.5 text-sm text-foreground"
    >
      <span className="flex items-center gap-2">
        <span aria-hidden="true" className="size-2 shrink-0 rounded-full bg-[var(--dot-zinc)]" />
        <span>
          <strong>All agents are paused.</strong> I can still answer questions.
        </span>
      </span>
      <PauseSwitch paused={true} variant="button" />
    </div>
  ) : null;

  if (goals.length === 0) {
    return (
      <>
        {pausedBanner}
        <div ref={scrollRef} className="flex-1 overflow-y-auto p-4 grid place-items-center text-sm text-muted-foreground text-center">
          No messages yet. Ask the Orchestrator a question below.
        </div>
      </>
    );
  }

  return (
    <>
      {pausedBanner}
      <div ref={scrollRef} onScroll={handleScroll} className="flex-1 overflow-y-auto overflow-x-hidden p-4 space-y-6">
      {hasOlder && olderHref && (
        <div className="flex justify-center">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={loadingOlder}
            onClick={() => startOlderTransition(() => router.replace(olderHref, { scroll: false }))}
          >
            {loadingOlder ? 'Loading…' : 'Show older'}
          </Button>
        </div>
      )}
      {goals.map((goal, index) => {
        const jobs = jobsByGoal[goal.id] ?? [];
        const orders =
          goal.kind === 'supplier_order' && goal.goal_id !== null
            ? (ordersByGoal[goal.goal_id] ?? [])
            : [];
        const cards = goal.reply_view?.cards ?? [];
        const badge = renderStatusBadge(goal, jobs.length);
        const showPlanCard =
          Boolean(goal.reply || goal.reply_view) ||
          (goal.kind !== 'opening' && goal.kind !== 'finished');
        return (
          <div key={goal.id} className="space-y-3 min-w-0">
            {goal.staff_text && (
              <div className="flex justify-end">
                <div className="bg-sidebar-accent text-foreground rounded-2xl rounded-br-sm px-3.5 py-2 text-sm max-w-[85%] break-words">
                  {goal.staff_text}
                </div>
              </div>
            )}
            <div className="flex items-start gap-3 min-w-0">
              <div className="size-8 shrink-0 rounded-lg bg-primary text-primary-foreground grid place-items-center">
                <Bot className="size-4" />
              </div>
              <div className="min-w-0 flex-1 space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-sm">Orchestrator</span>
                  <span className="text-xs text-muted-foreground tabular-nums">{formatDateTime(goal.created_at)}</span>
                  {badge}
                </div>
                {showPlanCard && (
                  <PlanCard
                    goalId={goal.id}
                    kind={goal.kind}
                    staffText={goal.staff_text}
                    reply={goal.reply}
                    replyView={goal.reply_view}
                    alreadyStarted={isPlanStarted(goals, index)}
                  />
                )}
                {cards.map((card) => (
                  <ChangeCard
                    key={card.id}
                    card={card}
                    initialStatus={cardStatuses[card.id]}
                    statusState={statusState}
                  />
                ))}
                <PageLinks links={goal.reply_view?.links} />
                <JobList jobs={jobs} />
                {orders.map((order) => (
                  <SupplierOrderCard key={order.id} order={order} />
                ))}
              </div>
            </div>
          </div>
        );
      })}
      </div>
    </>
  );
}
