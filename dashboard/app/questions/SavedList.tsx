'use client';

import { useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { cn } from '@/lib/utils';
import {
  addStaffEntryAction,
  confirmAnswerAction,
  undoSaveAction,
  type ConfirmTarget,
  type QuestionActionResult,
} from './actions';

const QUESTION_RESULT_EVENT = 'question-action-result';

export type LinkedEntry = { id: number; title: string };

export type SavedItem =
  | { key: string; kind: 'entry'; entryId: number; title: string; summary: string; status: 'unconfirmed' | 'approved'; canUndo: boolean; related: LinkedEntry[] }
  | { key: string; kind: 'fact'; sku: string; fact: string; title: string; summary: string; value: 'yes' | 'no'; confirmed: boolean; canUndo: boolean };

function ActionButton({
  idleLabel,
  pendingLabel,
  variant,
  run,
  successDetail,
}: {
  idleLabel: string;
  pendingLabel: string;
  variant?: 'default' | 'outline';
  run: () => Promise<QuestionActionResult>;
  successDetail: string;
}) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const [error, setError] = useState<string | null>(null);

  function handleClick() {
    setError(null);
    startTransition(async () => {
      try {
        const next = await run();
        if (next.outcome === 'ok' || next.outcome === 'handled' || next.outcome === 'stale') {
          const detail = next.outcome === 'ok' ? successDetail : next.message;
          window.dispatchEvent(new CustomEvent(QUESTION_RESULT_EVENT, { detail }));
          router.refresh();
          return;
        }
        setError(next.message);
      } catch (err) {
        setError(
          err instanceof Error && err.message ? err.message : 'Request failed. Please try again.'
        );
      }
    });
  }

  return (
    <div className="flex flex-col gap-1">
      <Button type="button" size="sm" variant={variant} disabled={pending} onClick={handleClick}>
        {pending ? pendingLabel : idleLabel}
      </Button>
      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
}

export function ConfirmButton({ target, label }: { target: ConfirmTarget; label: string }) {
  return (
    <ActionButton
      idleLabel="Confirm"
      pendingLabel="Confirming…"
      run={() => confirmAnswerAction(target)}
      successDetail={`Confirmed: ${label}`}
    />
  );
}

export function RelatedEntries({ entries }: { entries: LinkedEntry[] }) {
  if (entries.length === 0) {
    return null;
  }
  return (
    <p className="mt-1 text-xs text-muted-foreground break-words">
      Related:{' '}
      {entries.map((entry, index) => (
        <span key={entry.id}>
          {index > 0 ? ', ' : null}
          <a href={`#entry-${entry.id}`} className="underline underline-offset-2">
            {entry.title}
          </a>
        </span>
      ))}
    </p>
  );
}

export function SavedList({ items }: { items: SavedItem[] }) {
  return (
    <Card className="py-0 gap-0 overflow-hidden">
      <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
        <CardTitle className="text-[13.5px] font-semibold">Recent saves</CardTitle>
        <span className="text-xs text-muted-foreground tabular-nums">Last {items.length}</span>
      </CardHeader>

      {items.length === 0 ? (
        <div className="px-4 py-10 text-center text-sm text-muted-foreground">
          No recent saves yet.
        </div>
      ) : (
        <Table className="table-fixed">
          <TableHeader className="bg-sidebar">
            <TableRow className="hover:bg-transparent">
              <TableHead className="px-2 text-xs font-medium text-muted-foreground sm:px-4">Saved answer</TableHead>
              <TableHead className="w-28 px-2 text-xs font-medium text-muted-foreground sm:w-32 sm:px-4">Status</TableHead>
              <TableHead className="w-20 px-2 text-xs font-medium text-muted-foreground sm:w-24 sm:px-4">Action</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {items.map((item) => {
              const confirmed = item.kind === 'entry' ? item.status === 'approved' : item.confirmed;

              return (
                <TableRow
                  key={item.key}
                  id={item.kind === 'entry' && item.status === 'approved' ? `entry-${item.entryId}` : undefined}
                  className="hover:bg-sidebar/70"
                >
                  <TableCell className="px-2 py-3 whitespace-normal wrap-anywhere sm:px-4">
                    <div className="font-medium">{item.title}</div>
                    <div className="mt-0.5 text-xs text-muted-foreground">{item.summary}</div>
                    {item.kind === 'entry' ? <RelatedEntries entries={item.related} /> : null}
                  </TableCell>
                  <TableCell className="px-2 py-3 whitespace-normal wrap-anywhere sm:px-4">
                    <Badge variant="outline" className="gap-1.5 font-medium">
                      <span
                        aria-hidden="true"
                        className={cn(
                          'size-1.5 rounded-full shrink-0',
                          confirmed ? 'bg-[var(--dot-green)]' : 'bg-[var(--dot-amber)]'
                        )}
                      />
                      {confirmed ? 'Confirmed' : 'Unconfirmed'}
                    </Badge>
                  </TableCell>
                  <TableCell className="px-2 py-3 whitespace-normal wrap-anywhere sm:px-4">
                    {item.canUndo ? (
                      <ActionButton
                        idleLabel="Undo"
                        pendingLabel="Undoing…"
                        variant="outline"
                        run={() =>
                          undoSaveAction(
                            item.kind === 'entry'
                              ? { kind: 'entry', entryId: item.entryId }
                              : { kind: 'fact', sku: item.sku, fact: item.fact }
                          )
                        }
                        successDetail={`Undid: ${item.title}`}
                      />
                    ) : (
                      '—'
                    )}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}
    </Card>
  );
}

const QUESTION_ROWS = 1;
const ANSWER_ROWS = 3;

const TEXTAREA_CLASS_NAME =
  'w-full min-w-0 rounded-md border border-input bg-background px-3 py-2 text-base shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 md:text-sm';

export function StaffEntryForm() {
  const router = useRouter();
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
