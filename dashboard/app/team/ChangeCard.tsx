'use client';

import { useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { useRouterNudge } from '@/lib/useRouterNudge';
import {
  applyChangeCardAction,
  cancelChangeCardAction,
  type ApplyChangeCardResult,
  type ChangeCardDbStatus,
  type ChangeCardOutcome,
  type ChangeCardStatusEntry,
} from './actions';

export type ChangeCardKind =
  | 'stock'
  | 'minimum_stock'
  | 'event'
  | 'follow_ups'
  | 'supplier_order_arrived';

export type ChangeCardView = {
  id: number;
  kind: ChangeCardKind;
  target_label: string;
  summary: string;
  old_value: unknown;
  new_value: unknown;
};

type ChangeCardProps = {
  card: ChangeCardView;
  initialStatus?: ChangeCardStatusEntry;
  statusState?: 'loading' | 'ready' | 'error';
};

const KIND_LABELS: Record<ChangeCardKind, string> = {
  stock: 'Stock',
  minimum_stock: 'Minimum stock',
  event: 'Event',
  follow_ups: 'Follow-ups',
  supplier_order_arrived: 'Supplier order',
};

const STATUS_TO_OUTCOME: Record<Exclude<ChangeCardDbStatus, 'pending'>, ChangeCardOutcome> = {
  done: 'Done',
  stale: 'Stale',
  refused: 'Refused',
  cancelled: 'Cancelled',
};

const REQUEST_FAILED_MESSAGE = 'Could not reach the server. Reload to see if it went through.';

function formatCardValue(kind: ChangeCardKind, value: unknown): string {
  if (value === null || value === undefined) return 'None';
  if (typeof value === 'number' || typeof value === 'string' || typeof value === 'boolean') {
    return String(value);
  }
  if (typeof value === 'object' && !Array.isArray(value)) {
    const obj = value as Record<string, unknown>;
    if (kind === 'follow_ups' && typeof obj.paused === 'boolean') {
      return obj.paused ? 'Paused' : 'On';
    }
    if (kind === 'supplier_order_arrived' && typeof obj.status === 'string') {
      if (obj.status === 'received') return 'Arrived';
      if (Array.isArray(obj.lines)) {
        const items = obj.lines
          .map((line) => {
            if (line && typeof line === 'object') {
              const entry = line as Record<string, unknown>;
              return `${String(entry.sku ?? '')} × ${String(entry.qty ?? '')}`;
            }
            return '';
          })
          .filter(Boolean);
        return items.length > 0 ? `On the way (${items.join(', ')})` : 'On the way';
      }
      return obj.status;
    }
    if (kind === 'event' && typeof obj.name === 'string') {
      const parts = [
        obj.name,
        obj.starts_on && obj.ends_on ? `${String(obj.starts_on)} to ${String(obj.ends_on)}` : null,
        obj.sales_rise_from && obj.sales_rise_to
          ? `rise ${String(obj.sales_rise_from)} to ${String(obj.sales_rise_to)}`
          : null,
        obj.multiplier !== undefined ? `×${String(obj.multiplier)}` : null,
        Array.isArray(obj.affected_skus) && obj.affected_skus.length > 0
          ? obj.affected_skus.map(String).join(', ')
          : null,
      ].filter(Boolean);
      return parts.join(' · ');
    }
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export function ChangeCard({ card, initialStatus, statusState = 'ready' }: ChangeCardProps) {
  const router = useRouter();
  const [localOutcome, setLocalOutcome] = useState<{ result: ChangeCardOutcome; reason: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pendingAction, setPendingAction] = useState<'confirm' | 'cancel' | null>(null);
  const [pending, startTransition] = useTransition();
  const nudgeUntilServerDataArrives = useRouterNudge([initialStatus?.status], pending);

  const dbOutcome =
    initialStatus && initialStatus.status !== 'pending'
      ? {
          result: STATUS_TO_OUTCOME[initialStatus.status],
          reason: initialStatus.reason ?? '',
        }
      : null;

  const decided = localOutcome ?? dbOutcome;
  const kindLabel = KIND_LABELS[card.kind] ?? card.kind;

  const runCardAction = (actionKind: 'confirm' | 'cancel', run: () => Promise<ApplyChangeCardResult>) => {
    setPendingAction(actionKind);
    startTransition(async () => {
      setError(null);
      try {
        const res = await run();
        if (res.ok) {
          setLocalOutcome({ result: res.result, reason: res.reason });
          router.refresh();
          nudgeUntilServerDataArrives();
        } else {
          setError(res.error);
        }
      } catch {
        setError(REQUEST_FAILED_MESSAGE);
      } finally {
        setPendingAction(null);
      }
    });
  };

  return (
    <div className="mt-2 overflow-hidden rounded-lg border border-border bg-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted/30 px-3 py-1.5">
        <span className="min-w-0 break-words text-xs font-medium text-muted-foreground">{card.target_label}</span>
        <Badge variant="outline" className="shrink-0">
          {kindLabel}
        </Badge>
      </div>

      <div className="space-y-2 px-3 py-2.5">
        <p className="break-words text-sm font-medium text-foreground">{card.summary}</p>
        <dl className="grid grid-cols-1 gap-2 rounded-md bg-muted/30 px-2.5 py-2 text-xs sm:grid-cols-2">
          <div className="min-w-0 space-y-0.5">
            <dt className="text-muted-foreground">Old</dt>
            <dd className="break-words font-medium tabular-nums text-foreground">
              {formatCardValue(card.kind, card.old_value)}
            </dd>
          </div>
          <div className="min-w-0 space-y-0.5">
            <dt className="text-muted-foreground">New</dt>
            <dd className="break-words font-medium tabular-nums text-foreground">
              {formatCardValue(card.kind, card.new_value)}
            </dd>
          </div>
        </dl>
      </div>

      <div className="space-y-1.5 border-t border-border bg-muted/40 px-3 py-2.5">
        {decided ? (
          <div className="flex flex-wrap items-baseline gap-2">
            {decided.result === 'Done' ? (
              <span className="text-xs font-medium text-[var(--dot-green)]">Done</span>
            ) : decided.result === 'Stale' ? (
              <span className="text-xs font-medium text-amber-700">Stale</span>
            ) : decided.result === 'Cancelled' ? (
              <span className="text-xs font-medium text-muted-foreground">Cancelled</span>
            ) : (
              <span className="text-xs font-medium text-destructive">Refused</span>
            )}
            {decided.reason ? (
              <span className="break-words text-xs text-muted-foreground">{decided.reason}</span>
            ) : null}
          </div>
        ) : statusState === 'loading' && !initialStatus ? (
          <span className="text-xs text-muted-foreground">Checking status…</span>
        ) : initialStatus?.status === 'pending' && statusState !== 'error' ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground">Nothing changes until you confirm.</span>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                size="sm"
                disabled={pending}
                onClick={() => runCardAction('confirm', () => applyChangeCardAction(card.id))}
              >
                {pending && pendingAction === 'confirm' ? 'Confirming…' : 'Confirm'}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={pending}
                onClick={() => runCardAction('cancel', () => cancelChangeCardAction(card.id))}
              >
                {pending && pendingAction === 'cancel' ? 'Cancelling…' : 'Cancel'}
              </Button>
            </div>
          </div>
        ) : (
          <span role="alert" className="text-xs text-destructive">
            Could not check this card.
          </span>
        )}
        {error ? (
          <p role="alert" className="text-xs text-destructive">
            {error}
          </p>
        ) : null}
      </div>
    </div>
  );
}
