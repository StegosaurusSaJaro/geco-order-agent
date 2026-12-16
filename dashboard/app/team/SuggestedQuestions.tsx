'use client';

import { useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { askSuggestedQuestionAction } from './actions';

type SuggestedQuestionsProps = {
  hasWaitingSupplierOrder: boolean;
  hasUnfinishedJobs: boolean;
};

export function pickSuggestedQuestions(
  hasWaitingSupplierOrder: boolean,
  hasUnfinishedJobs: boolean,
): readonly [string, string, string] {
  if (hasWaitingSupplierOrder) {
    return ['Why this many?', 'Who gets the Offer?', 'How is it going?'];
  }
  if (hasUnfinishedJobs) {
    return ['How is it going?', 'What is running low?', 'Who has gone quiet?'];
  }
  return ['What should we prepare for?', 'What is running low?', 'Who has gone quiet?'];
}

export function SuggestedQuestions({
  hasWaitingSupplierOrder,
  hasUnfinishedJobs,
}: SuggestedQuestionsProps) {
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();
  const router = useRouter();
  const questions = pickSuggestedQuestions(hasWaitingSupplierOrder, hasUnfinishedJobs);

  const handleTap = (question: string) => {
    if (pending) return;
    startTransition(async () => {
      const result = await askSuggestedQuestionAction(question);
      if (result.ok) {
        setError(null);
        router.refresh();
      } else {
        setError(result.error);
      }
    });
  };

  return (
    <div className="border-t border-border bg-card px-3 py-2">
      <div className="flex flex-nowrap gap-2 overflow-x-auto sm:flex-wrap" aria-label="Suggested questions">
        {questions.map((question) => (
          <button
            key={question}
            type="button"
            disabled={pending}
            onClick={() => handleTap(question)}
            className="shrink-0 whitespace-nowrap rounded-full border border-input bg-background px-3 py-1 text-[13px] font-medium text-foreground transition-colors hover:bg-accent disabled:opacity-50"
          >
            {question}
          </button>
        ))}
      </div>
      {error && (
        <p role="alert" className="mt-1.5 text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
