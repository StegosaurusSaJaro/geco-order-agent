'use client';

import { useEffect, useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { useRouterNudge } from '@/lib/useRouterNudge';
import { startGoalAction } from './actions';
import { ReplyText } from './ReplyText';

export type PlanItemView = {
  item: string;
  agent: 'restock' | 'follow_up';
  task: string;
  target: string;
  reason: string;
  waits_for: string | null;
};

export type MissedWorkView = { kind: string; target: string; reason: string };
export type ReplyView = {
  advice_only: boolean;
  items: PlanItemView[];
  missed_work: MissedWorkView[];
  refused_items: string[];
  key?: string;
  follow_ups?: unknown;
};

type PlanCardProps = {
  goalId: number;
  kind: string;
  staffText: string | null;
  reply: string | null;
  replyView: ReplyView | null;
  alreadyStarted?: boolean;
  createdAt?: string;
  pickedUpAt?: string | null;
  showProgress?: boolean;
  sending?: boolean;
};

const SLOW_MS = 20_000;
const OFFLINE_MS = 60_000;

function progressText(createdAt: string, pickedUpAt: string | null, now: number, sending?: boolean): string {
  const created = Date.parse(createdAt);
  const elapsed = Number.isFinite(created) ? Math.max(0, now - created) : 0;
  if (sending) return elapsed >= SLOW_MS ? 'Sending… This is taking longer than usual.' : 'Sending…';
  if (!pickedUpAt && elapsed >= OFFLINE_MS) return 'No answer yet. The assistant may be offline.';
  const base = pickedUpAt ? 'Reading your question and looking it up…' : 'Sent. Waiting for the assistant…';
  return elapsed >= SLOW_MS ? `${base} This is taking longer than usual.` : base;
}

export function PlanCard({ kind, reply, replyView, alreadyStarted = false, createdAt, pickedUpAt = null, showProgress = false, sending = false }: PlanCardProps) {
  const router = useRouter();
  const items = replyView?.items ?? [];
  const [checked, setChecked] = useState<boolean[]>(() => items.map(() => true));
  const [started, setStarted] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();
  const nudgeUntilServerDataArrives = useRouterNudge([alreadyStarted], pending);
  const [now, setNow] = useState(() => Date.now());
  const trackProgress = !reply && !replyView && kind === 'question' && showProgress && Boolean(createdAt);

  useEffect(() => {
    if (!trackProgress) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [trackProgress]);

  useEffect(() => {
    setChecked(items.map(() => true));
  }, [items.length]);

  if (!reply && !replyView) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <span className="inline-flex items-center gap-1" aria-hidden="true">
          <span className="size-1.5 rounded-full bg-current animate-pulse motion-reduce:animate-none" />
          <span className="size-1.5 rounded-full bg-current animate-pulse motion-reduce:animate-none [animation-delay:150ms]" />
          <span className="size-1.5 rounded-full bg-current animate-pulse motion-reduce:animate-none [animation-delay:300ms]" />
        </span>
        <span>{trackProgress && createdAt ? progressText(createdAt, pickedUpAt, now, sending) : 'Working on it…'}</span>
      </div>
    );
  }

  const isStarted = started || alreadyStarted;
  const selectedItems = items.filter((_, index) => checked[index]).map((planItem) => planItem.item);
  const anySelected = selectedItems.length > 0;
  const missedWork = replyView?.missed_work ?? [];
  const refusedItems = replyView?.refused_items ?? [];
  const handleToggle = (index: number) => setChecked((prev) => prev.map((v, i) => (i === index ? !v : v)));

  function handleStart() {
    startTransition(async () => {
      setError(null);
      const result = await startGoalAction('Do all', selectedItems);
      if (result.ok) {
        setStarted(true);
        router.refresh();
        nudgeUntilServerDataArrives();
      } else {
        setError(result.error);
      }
    });
  }

  return (
    <div className="min-w-0">
      {reply ? <ReplyText reply={reply} /> : null}
      {kind === 'question' && items.length > 0 ? (
        <div className="mt-2 overflow-hidden rounded-lg border border-border bg-card">
          <div className="divide-y divide-border">
            {items.map((planItem, index) => {
              const isChecked = checked[index] ?? true;
              return (
                <label key={`${planItem.item}-${planItem.target}-${index}`} className="flex cursor-pointer items-start gap-3 px-3 py-2.5">
                  <input type="checkbox" checked={isChecked} disabled={pending || isStarted} onChange={() => handleToggle(index)} className="mt-0.5 size-4 shrink-0 rounded border-input accent-primary" />
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={isChecked ? 'break-words text-sm font-medium text-foreground' : 'break-words text-sm font-medium text-muted-foreground line-through'}>
                        {planItem.item}
                      </span>
                      <Badge variant="outline" className="shrink-0">{planItem.agent}</Badge>
                    </div>
                    <p className="break-words text-xs text-foreground/90">{planItem.task}</p>
                    <p className="break-words text-xs text-muted-foreground">{planItem.reason}</p>
                  </div>
                </label>
              );
            })}
          </div>
          <div className="space-y-1.5 border-t border-border bg-muted/40 px-3 py-2.5">
            {isStarted ? (
              <p className="text-xs text-muted-foreground">You started this work.</p>
            ) : (
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-muted-foreground">
                  Untick anything you don&apos;t want. Nothing starts until you tap.
                </p>
                <Button type="button" size="sm" disabled={pending || !anySelected} onClick={handleStart}>
                  {pending ? 'Starting…' : 'Do all'}
                </Button>
              </div>
            )}
            {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : null}
          </div>
        </div>
      ) : null}
      {missedWork.length > 0 || refusedItems.length > 0 ? (
        <div className="mt-2 space-y-1 rounded-md bg-muted/50 px-3 py-2 text-xs text-muted-foreground">
          {missedWork.map((entry, index) => (
            <p key={`${entry.kind}-${entry.target}-${index}`} className="break-words">
              {entry.kind}: {entry.target} ({entry.reason})
            </p>
          ))}
          {refusedItems.length > 0 ? <p className="break-words">Skipped: {refusedItems.join(', ')}</p> : null}
        </div>
      ) : null}
    </div>
  );
}
