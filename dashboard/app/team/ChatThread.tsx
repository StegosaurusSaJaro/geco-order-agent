'use client';

import { useEffect, useRef, useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { ArrowDown, Bot } from 'lucide-react';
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
import type { LocalMessage } from './TeamChat';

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
  localMessages?: LocalMessage[];
  jobsByGoal: Record<number, JobRow[]>;
  ordersByGoal?: Record<number, SupplierOrderView[]>;
  hasOlder?: boolean;
  olderHref?: string;
  agentsPaused?: boolean;
  scrollSignal?: number;
  hasWaitingMessage?: boolean;
  onRetry?: (localId: string) => void;
  onFollowUp?: (question: string) => void;
};

const NEAR_BOTTOM_PX = 80;
const CARD_STATUS_TIMEOUT_MS = 5000;
const POLL_MAX_MS = 180_000;
const QUIET_BADGE_KEYS = new Set(['records', 'talk', 'ask_what_meant', 'not_in_records']);

function parseFollowUps(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  return [...new Set(raw.flatMap((v) => (typeof v === 'string' && v.trim().length > 0 && v.trim().length <= 80 ? [v.trim()] : [])))].slice(0, 3);
}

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
    if (goal.reply_view.key && QUIET_BADGE_KEYS.has(goal.reply_view.key)) return null;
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
  localMessages = [],
  jobsByGoal,
  ordersByGoal = {},
  hasOlder = false,
  olderHref,
  agentsPaused = false,
  scrollSignal = 0,
  hasWaitingMessage = false,
  onRetry,
  onFollowUp,
}: ChatThreadProps) {
  const router = useRouter();
  const [loadingOlder, startOlderTransition] = useTransition();
  const [cardStatuses, setCardStatuses] = useState<Record<number, ChangeCardStatusEntry>>({});
  const [statusState, setStatusState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [refreshTick, setRefreshTick] = useState(0);
  const [showNewest, setShowNewest] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const mountedRef = useRef(false);
  const nearBottomRef = useRef(true);
  const prevLengthRef = useRef(0);
  const prevScrollRef = useRef(scrollSignal);
  const prevSigRef = useRef('');
  const mountedAtRef = useRef(Date.now());
  const ownGoalIdsRef = useRef(new Set<number>());
  for (const m of localMessages) if (m.goalId !== null) ownGoalIdsRef.current.add(m.goalId);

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
  const latestSignature = latestGoal
    ? JSON.stringify([latestGoal.id, latestGoal.reply, latestGoal.reply_view, jobsByGoal[latestGoal.id] ?? []])
    : '';

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (!mountedRef.current) {
      mountedRef.current = true;
      el.scrollTop = el.scrollHeight;
      prevLengthRef.current = goals.length;
      prevScrollRef.current = scrollSignal;
      prevSigRef.current = latestSignature;
      return;
    }
    if (scrollSignal !== prevScrollRef.current) {
      prevScrollRef.current = scrollSignal;
      el.scrollTop = el.scrollHeight;
      nearBottomRef.current = true;
      setShowNewest(false);
    } else if (nearBottomRef.current) {
      el.scrollTop = el.scrollHeight;
      setShowNewest(false);
    } else if (latestSignature !== prevSigRef.current && !(latestGoal && !latestGoal.reply && !latestGoal.reply_view && ownGoalIdsRef.current.delete(latestGoal.id))) setShowNewest(true);
    prevLengthRef.current = goals.length;
    prevSigRef.current = latestSignature;
  }, [goals.length, latestSignature, localMessages.length, scrollSignal]);

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    nearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
    if (nearBottomRef.current) setShowNewest(false);
  };
  let latestAnsweredIdx = -1;
  for (let i = goals.length - 1; i >= 0; i--) {
    if (goals[i].kind === 'question' && (goals[i].reply || goals[i].reply_view)) { latestAnsweredIdx = i; break; }
  }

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

  if (goals.length === 0 && localMessages.length === 0) {
    return (
      <>
        {pausedBanner}
        <div ref={scrollRef} role="log" aria-live="polite" className="flex-1 overflow-y-auto p-4 grid place-items-center text-sm text-muted-foreground text-center">
          No messages yet. Ask the Operations Assistant a question below.
        </div>
      </>
    );
  }

  return (
    <>
      {pausedBanner}
      <div className="relative flex min-h-0 flex-1 flex-col">
      <div ref={scrollRef} role="log" aria-live="polite" onScroll={handleScroll} className="flex-1 overflow-y-auto overflow-x-hidden p-4 space-y-6">
      {hasOlder && olderHref && (
        <div className="flex justify-center">
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="min-h-9 sm:min-h-8"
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
        const showProgress = goal.kind === 'question' && !goal.reply && !goal.reply_view && Number.isFinite(Date.parse(goal.created_at)) && mountedAtRef.current - Date.parse(goal.created_at) < POLL_MAX_MS;
        const followUps = !hasWaitingMessage && index === latestAnsweredIdx ? parseFollowUps(goal.reply_view?.follow_ups) : [];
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
                  <span className="font-semibold text-sm">Operations Assistant</span>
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
                    createdAt={goal.created_at}
                    pickedUpAt={goal.picked_up_at}
                    showProgress={showProgress}
                  />
                )}
                {followUps.length > 0 && (
                  <div className="flex flex-wrap gap-2 pt-1 min-w-0" aria-label="Follow-up questions">
                    {followUps.map((q) => (
                      <button key={q} type="button" onClick={() => onFollowUp?.(q)} className="min-h-9 max-w-full [overflow-wrap:anywhere] rounded-full border border-input bg-background px-3 py-1.5 text-left text-[13px] font-medium text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50">{q}</button>
                    ))}
                  </div>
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
      {localMessages.map((msg) => (
        <div key={msg.localId} className="space-y-3 min-w-0">
          <div className="flex justify-end"><div className="bg-sidebar-accent text-foreground rounded-2xl rounded-br-sm px-3.5 py-2 text-sm max-w-[85%] break-words">{msg.text}</div></div>
          <div className="flex items-start gap-3 min-w-0">
            <div className="size-8 shrink-0 rounded-lg bg-primary text-primary-foreground grid place-items-center"><Bot className="size-4" /></div>
            <div className="min-w-0 flex-1 space-y-2">
              <div className="flex flex-wrap items-center gap-2"><span className="font-semibold text-sm">Operations Assistant</span><span className="text-xs text-muted-foreground tabular-nums">{formatDateTime(msg.createdAt)}</span>{msg.status !== 'sending' && <Badge variant="outline">{msg.status === 'failed' ? 'Not sent' : 'Working'}</Badge>}</div>
              {msg.status === 'failed' ? (
                <div className="flex flex-wrap items-center gap-2 text-sm"><span role="alert" className="text-destructive break-words">Not sent.{msg.error ? ` ${msg.error}` : ''}</span><Button type="button" variant="outline" size="sm" className="min-h-9" onClick={() => onRetry?.(msg.localId)}>Try again</Button></div>
              ) : (
                <PlanCard goalId={0} kind="question" staffText={msg.text} reply={null} replyView={null} createdAt={msg.createdAt} pickedUpAt={null} showProgress={true} sending={msg.status === 'sending'} />
              )}
            </div>
          </div>
        </div>
      ))}
      </div>
      {showNewest && (
        <Button type="button" variant="outline" size="sm" onClick={() => { if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight; nearBottomRef.current = true; setShowNewest(false); }} className="absolute bottom-3 left-1/2 min-h-9 -translate-x-1/2 rounded-full bg-background/95 shadow-sm"><ArrowDown className="size-3.5" />Newest</Button>
      )}
      </div>
    </>
  );
}
