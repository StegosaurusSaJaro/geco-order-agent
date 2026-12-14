'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';

export type QuestionActionOutcome = 'ok' | 'handled' | 'stale' | 'error';

export type QuestionActionResult = {
  outcome: QuestionActionOutcome;
  message: string;
};

type Supabase = Awaited<ReturnType<typeof requireUser>>['supabase'];

type RpcResponse = {
  data: unknown;
  error: { code?: string; message: string } | null;
};

const QUESTIONS_PATH = '/questions';

const SENT_TO_BUYER_MESSAGE = 'Sent to Buyer.';
const ALREADY_HANDLED_MESSAGE = 'Already handled.';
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
