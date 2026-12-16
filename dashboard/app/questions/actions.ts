'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';

export type QuestionActionOutcome = 'ok' | 'handled' | 'stale' | 'error';

export type QuestionActionResult = {
  outcome: QuestionActionOutcome;
  message: string;
};

export type ConfirmTarget =
  | { kind: 'entry'; entryId: number }
  | { kind: 'fact'; sku: string; fact: string; value: 'yes' | 'no' };

export type UndoTarget =
  | { kind: 'entry'; entryId: number }
  | { kind: 'fact'; sku: string; fact: string };

type Supabase = Awaited<ReturnType<typeof requireUser>>['supabase'];

type RpcResponse = {
  data: unknown;
  error: { code?: string; message: string } | null;
};

const QUESTIONS_PATH = '/questions';
const STALE_VALUE_SQLSTATE = '22023';

const SENT_TO_BUYER_MESSAGE = 'Sent to Buyer.';
const ALREADY_HANDLED_MESSAGE = 'Already handled.';
const CONFIRMED_MESSAGE = 'Confirmed.';
const UNDONE_MESSAGE = 'Save undone.';
const ADDED_MESSAGE =
  'Added. The curator files it under Confirm shortly, unless it has prices, stock counts or discounts.';
const ALREADY_CHANGED_MESSAGE =
  'Already changed, reload to see the current answer.';
const STALE_VALUE_MESSAGE =
  'The saved value changed since the page loaded. Reloading to see the current answer.';
const UNEXPECTED_RESPONSE_MESSAGE = 'Unexpected action response.';

export async function runQuestionAction(
  execute: (supabase: Supabase) => PromiseLike<RpcResponse>,
  expectedSuccess: string,
  successMessage: string,
  handledMessage: string,
  staleError?: { sqlState: string; message: string }
): Promise<QuestionActionResult> {
  const { supabase } = await requireUser();
  const { data, error } = await execute(supabase);
  revalidatePath(QUESTIONS_PATH);

  if (error) {
    if (staleError && error.code === staleError.sqlState) {
      return { outcome: 'stale', message: staleError.message };
    }
    return { outcome: 'error', message: error.message };
  }

  if (data === expectedSuccess) {
    return { outcome: 'ok', message: successMessage };
  }
  if (data === 'handled') {
    return { outcome: 'handled', message: handledMessage };
  }
  return { outcome: 'error', message: UNEXPECTED_RESPONSE_MESSAGE };
}

export async function answerQuestionAction(
  id: number,
  answer: string
): Promise<QuestionActionResult> {
  return runQuestionAction(
    (supabase) =>
      supabase.rpc('answer_question', { p_id: id, p_answer: answer }),
    'answered',
    SENT_TO_BUYER_MESSAGE,
    ALREADY_HANDLED_MESSAGE
  );
}

export async function confirmAnswerAction(
  target: ConfirmTarget
): Promise<QuestionActionResult> {
  const params =
    target.kind === 'entry'
      ? { p_entry_id: target.entryId }
      : { p_sku: target.sku, p_fact: target.fact, p_value: target.value };

  return runQuestionAction(
    (supabase) => supabase.rpc('confirm_answer', params),
    'confirmed',
    CONFIRMED_MESSAGE,
    ALREADY_CHANGED_MESSAGE,
    { sqlState: STALE_VALUE_SQLSTATE, message: STALE_VALUE_MESSAGE }
  );
}

export async function undoSaveAction(
  target: UndoTarget
): Promise<QuestionActionResult> {
  const params =
    target.kind === 'entry'
      ? { p_entry_id: target.entryId }
      : { p_sku: target.sku, p_fact: target.fact };

  return runQuestionAction(
    (supabase) => supabase.rpc('undo_save', params),
    'undone',
    UNDONE_MESSAGE,
    ALREADY_CHANGED_MESSAGE
  );
}

export async function addStaffEntryAction(
  question: string,
  answer: string
): Promise<QuestionActionResult> {
  return runQuestionAction(
    (supabase) =>
      supabase.rpc('add_staff_entry', { p_question: question, p_answer: answer }),
    'added',
    ADDED_MESSAGE,
    ALREADY_HANDLED_MESSAGE
  );
}
