'use client';

import { useEffect, useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Button } from '@/components/ui/button';
import { useRouterNudge } from '@/lib/useRouterNudge';
import {
  approveWordAction,
  dismissWordAction,
  type WordDecisionResult,
} from './actions';

export type ProductOption = {
  sku: string;
  name: string;
};

const SELECT_CLASS_NAME =
  'h-8 w-full min-w-0 rounded-md border border-input bg-background px-2 text-base shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 sm:w-64 md:text-sm';

const WORD_RESULT_EVENT = 'word-decision-result';

export function WordOutcome() {
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    function onResult(event: Event) {
      if (event instanceof CustomEvent) setMessage(event.detail);
    }
    window.addEventListener(WORD_RESULT_EVENT, onResult);
    return () => window.removeEventListener(WORD_RESULT_EVENT, onResult);
  }, []);

  return message ? (
    <div role="status" className="border-b border-border px-4 py-3 text-sm break-words">
      {message}
    </div>
  ) : null;
}

export function WordActions({
  ids,
  word,
  canApprove,
  dismissLabel,
  products,
}: {
  ids: number[];
  word: string;
  canApprove: boolean;
  dismissLabel: string;
  products: ProductOption[];
}) {
  const router = useRouter();
  const [sku, setSku] = useState(products[0]?.sku ?? '');
  const [pending, startTransition] = useTransition();
  const nudgeUntilServerDataArrives = useRouterNudge([], pending);
  const [pendingDecision, setPendingDecision] = useState<'approve' | 'dismiss' | null>(null);
  const [error, setError] = useState<string | null>(null);

  const selectedSku = products.some((product) => product.sku === sku)
    ? sku
    : (products[0]?.sku ?? '');

  function decide(
    decision: 'approve' | 'dismiss',
    run: () => Promise<WordDecisionResult>
  ) {
    setPendingDecision(decision);
    setError(null);
    startTransition(async () => {
      try {
        const next = await run();
        if (next.outcome === 'error') {
          setError(next.message);
        } else {
          window.dispatchEvent(
            new CustomEvent(WORD_RESULT_EVENT, { detail: `“${word}”: ${next.message}` })
          );
        }
        router.refresh();
        nudgeUntilServerDataArrives();
      } catch (err) {
        setError(
          err instanceof Error && err.message
            ? err.message
            : 'Request failed. Please try again.'
        );
      } finally {
        setPendingDecision(null);
      }
    });
  }

  return (
    <div className="flex shrink-0 flex-col gap-2 sm:items-end">
      {canApprove && products.length > 1 ? (
        <select
          aria-label={`Product for ${word}`}
          value={selectedSku}
          onChange={(event) => setSku(event.target.value)}
          disabled={pending}
          className={SELECT_CLASS_NAME}
        >
          {products.map((product) => (
            <option key={product.sku} value={product.sku}>
              {product.name}
            </option>
          ))}
        </select>
      ) : null}
      <div className="flex flex-wrap gap-2">
        {canApprove && selectedSku ? (
          <Button
            type="button"
            size="sm"
            disabled={pending}
            onClick={() => decide('approve', () => approveWordAction(ids, selectedSku))}
          >
            {pendingDecision === 'approve' ? 'Approving…' : 'Approve'}
          </Button>
        ) : null}
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={pending}
          onClick={() => decide('dismiss', () => dismissWordAction(ids))}
        >
          {pendingDecision === 'dismiss' ? 'Saving…' : dismissLabel}
        </Button>
      </div>
      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
}
