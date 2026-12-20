'use client';

import { useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Button } from '@/components/ui/button';
import { useRouterNudge } from '@/lib/useRouterNudge';
import {
  dismissFlagAction,
  releaseFlagAction,
  type FlagReviewResult,
} from './actions';

export function FlagActions({ id }: { id: number }) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const nudgeUntilServerDataArrives = useRouterNudge([], pending);
  const [pendingDecision, setPendingDecision] = useState<'release' | 'dismiss' | null>(null);
  const [result, setResult] = useState<FlagReviewResult | null>(null);

  function handleDecision(decision: 'release' | 'dismiss') {
    setPendingDecision(decision);
    setResult(null);
    startTransition(async () => {
      try {
        const next =
          decision === 'release'
            ? await releaseFlagAction(id)
            : await dismissFlagAction(id);
        setResult(next);
        router.refresh();
        nudgeUntilServerDataArrives();
      } catch (err) {
        setResult({
          outcome: 'error',
          message:
            err instanceof Error && err.message
              ? err.message
              : 'Request failed. Please try again.',
        });
      } finally {
        setPendingDecision(null);
      }
    });
  }

  return (
    <div className="flex flex-col items-end gap-1.5">
      <div className="flex items-center gap-2">
        <Button
          type="button"
          size="sm"
          disabled={pending}
          onClick={() => handleDecision('release')}
        >
          {pending && pendingDecision === 'release' ? 'Releasing…' : 'Release'}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={pending}
          onClick={() => handleDecision('dismiss')}
        >
          {pending && pendingDecision === 'dismiss' ? 'Dismissing…' : 'Dismiss'}
        </Button>
      </div>
      {result && (result.outcome === 'error' || result.outcome === 'handled') ? (
        <span
          role="status"
          className={
            result.outcome === 'error'
              ? 'text-xs text-destructive'
              : 'text-xs text-muted-foreground'
          }
        >
          {result.message}
        </span>
      ) : null}
    </div>
  );
}
