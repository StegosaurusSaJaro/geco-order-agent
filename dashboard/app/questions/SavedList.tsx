'use client';

import { useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Button } from '@/components/ui/button';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { useRouterNudge } from '@/lib/useRouterNudge';
import { addStaffEntryAction } from './actions';

const QUESTION_ROWS = 1;
const ANSWER_ROWS = 3;

const TEXTAREA_CLASS_NAME =
  'w-full min-w-0 rounded-md border border-input bg-background px-3 py-2 text-base shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 md:text-sm';

export function StaffEntryForm() {
  const router = useRouter();
  const nudgeUntilServerDataArrives = useRouterNudge();
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState('');
  const [pending, startTransition] = useTransition();
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  function handleSubmit() {
    const trimmedQuestion = question.trim();
    const trimmedAnswer = answer.trim();
    setMessage(null);
    if (!trimmedQuestion || !trimmedAnswer) {
      setError('Write a question and an answer first.');
      return;
    }
    setError(null);
    startTransition(async () => {
      try {
        const result = await addStaffEntryAction(trimmedQuestion, trimmedAnswer);
        if (result.outcome === 'ok') {
          setQuestion('');
          setAnswer('');
          setMessage(result.message);
          router.refresh();
          nudgeUntilServerDataArrives();
          return;
        }
        setError(result.message);
      } catch (err) {
        setError(
          err instanceof Error && err.message ? err.message : 'Request failed. Please try again.'
        );
      }
    });
  }

  return (
    <Card className="py-0 gap-0 overflow-hidden">
      <CardHeader className="border-b border-border px-4 py-3">
        <CardTitle className="text-[13.5px] font-semibold">Add an answer</CardTitle>
      </CardHeader>
      <div className="flex flex-col gap-2 px-4 py-3.5">
        <textarea
          rows={QUESTION_ROWS}
          aria-label="Question"
          placeholder="A question Buyers ask"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          disabled={pending}
          className={TEXTAREA_CLASS_NAME}
        />
        <textarea
          rows={ANSWER_ROWS}
          aria-label="Answer"
          placeholder="The answer Buyers will see once you confirm it"
          value={answer}
          onChange={(event) => setAnswer(event.target.value)}
          disabled={pending}
          className={TEXTAREA_CLASS_NAME}
        />
        <div className="flex justify-end">
          <Button type="button" size="sm" disabled={pending} onClick={handleSubmit}>
            {pending ? 'Adding…' : 'Add answer'}
          </Button>
        </div>
        {message ? (
          <p role="status" className="text-xs text-muted-foreground">
            {message}
          </p>
        ) : null}
        {error ? (
          <p role="alert" className="text-xs text-destructive">
            {error}
          </p>
        ) : null}
      </div>
    </Card>
  );
}
