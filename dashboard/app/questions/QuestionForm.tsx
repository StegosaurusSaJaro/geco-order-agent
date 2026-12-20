'use client';

import { useEffect, useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Button } from '@/components/ui/button';
import { useRouterNudge } from '@/lib/useRouterNudge';
import { answerQuestionAction } from './actions';

export type QuestionKind = 'product_fact' | 'policy';
export type ProductFact = 'gluten_free' | 'contains_nuts' | 'halal';

const QUESTION_RESULT_EVENT = 'question-action-result';
const POLICY_ROWS = 2;

const TEXTAREA_CLASS_NAME =
  'w-full min-w-0 rounded-md border border-input bg-background px-3 py-2 text-base shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 md:text-sm';

const FACT_BUTTON_LABELS: Record<ProductFact, { yes: string; no: string; group: string }> = {
  gluten_free: {
    yes: 'Yes, gluten-free',
    no: 'No, contains gluten',
    group: 'Gluten-free answer',
  },
  contains_nuts: {
    yes: 'Yes, contains nuts',
    no: 'No, nut-free',
    group: 'Contains nuts answer',
  },
  halal: {
    yes: 'Yes, halal',
    no: 'No, not halal',
    group: 'Halal answer',
  },
};

export function QuestionOutcome() {
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    function onResult(event: Event) {
      if (event instanceof CustomEvent) setMessage(event.detail);
    }
    window.addEventListener(QUESTION_RESULT_EVENT, onResult);
    return () => window.removeEventListener(QUESTION_RESULT_EVENT, onResult);
  }, []);

  return message ? (
    <div role="status" className="border-b border-border px-4 py-3 text-sm break-words">
      {message}
    </div>
  ) : null;
}

export function QuestionForm({
  id,
  kind,
  fact,
}: {
  id: number;
  kind: QuestionKind;
  fact: ProductFact | null;
}) {
  const router = useRouter();
  const nudgeUntilServerDataArrives = useRouterNudge();
  const [choice, setChoice] = useState<'yes' | 'no' | null>(null);
  const [answer, setAnswer] = useState('');
  const [pending, startTransition] = useTransition();
  const [error, setError] = useState<string | null>(null);

  function submitAnswer(value: string) {
    setError(null);
    startTransition(async () => {
      try {
        const result = await answerQuestionAction(id, value);
        if (result.outcome === 'ok' || result.outcome === 'handled') {
          window.dispatchEvent(
            new CustomEvent(QUESTION_RESULT_EVENT, { detail: result.message })
          );
          router.refresh();
          nudgeUntilServerDataArrives();
          return;
        }
        setError(result.message);
        if (result.outcome === 'stale') {
          router.refresh();
          nudgeUntilServerDataArrives();
        }
      } catch (err) {
        setError(
          err instanceof Error && err.message
            ? err.message
            : 'Request failed. Please try again.'
        );
      }
    });
  }

  function handlePolicySubmit() {
    const trimmed = answer.trim();
    if (!trimmed) {
      setError('Write an answer first.');
      return;
    }
    submitAnswer(trimmed);
  }

  const labels = fact
    ? FACT_BUTTON_LABELS[fact]
    : { yes: 'Yes', no: 'No', group: 'Product fact answer' };

  return (
    <div className="flex w-full shrink-0 flex-col gap-2 sm:w-80">
      {kind === 'product_fact' ? (
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label={labels.group} className="flex flex-wrap gap-2">
            <Button
              type="button"
              size="sm"
              variant={choice === 'yes' ? 'default' : 'outline'}
              aria-pressed={choice === 'yes'}
              disabled={pending}
              onClick={() => setChoice('yes')}
            >
              {labels.yes}
            </Button>
            <Button
              type="button"
              size="sm"
              variant={choice === 'no' ? 'default' : 'outline'}
              aria-pressed={choice === 'no'}
              disabled={pending}
              onClick={() => setChoice('no')}
            >
              {labels.no}
            </Button>
          </div>
          <Button
            type="button"
            size="sm"
            disabled={pending || choice === null}
            onClick={() => choice && submitAnswer(choice)}
          >
            {pending ? 'Saving…' : 'Save answer'}
          </Button>
        </div>
      ) : (
        <>
          <textarea
            rows={POLICY_ROWS}
            aria-label="Answer"
            placeholder="Write the answer other Buyers will get once you confirm it"
            value={answer}
            onChange={(event) => setAnswer(event.target.value)}
            disabled={pending}
            className={TEXTAREA_CLASS_NAME}
          />
          <div className="flex justify-end">
            <Button type="button" size="sm" disabled={pending} onClick={handlePolicySubmit}>
              {pending ? 'Saving…' : 'Save answer'}
            </Button>
          </div>
        </>
      )}
      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
}
