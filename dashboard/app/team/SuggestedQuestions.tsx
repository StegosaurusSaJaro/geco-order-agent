'use client';

type SuggestedQuestionsProps = {
  hasWaitingSupplierOrder: boolean;
  hasUnfinishedJobs: boolean;
  disabledQuestions?: Set<string>;
  onSelect: (question: string) => void;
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
  disabledQuestions,
  onSelect,
}: SuggestedQuestionsProps) {
  const questions = pickSuggestedQuestions(hasWaitingSupplierOrder, hasUnfinishedJobs);

  return (
    <div className="border-t border-border bg-card px-3 py-2">
      <div className="flex flex-nowrap gap-2 overflow-x-auto sm:flex-wrap" aria-label="Suggested questions">
        {questions.map((question) => (
          <button
            key={question}
            type="button"
            disabled={disabledQuestions?.has(question)}
            onClick={() => onSelect(question)}
            className="min-h-9 shrink-0 whitespace-nowrap rounded-full border border-input bg-background px-3 py-1.5 text-[13px] font-medium text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {question}
          </button>
        ))}
      </div>
    </div>
  );
}
