'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';
import type { QuestionActionResult } from '@/app/questions/actions';

export type SettleMode = 'keep' | 'still_correct';

export type SettleAnswersInput = {
  keepId: number;
  otherId: number;
  mode: SettleMode;
  keepStatus: 'unconfirmed' | 'approved';
  otherStatus: 'unconfirmed' | 'approved';
  keepAnswer: string;
  otherAnswer: string;
  confirmedNow?: boolean;
};

const KNOWLEDGE_PATH = '/knowledge';
const QUESTIONS_PATH = '/questions';
const STALE_VALUE_SQLSTATE = '22023';

const STALE_ANSWER_MESSAGE =
  'An answer changed since the page loaded. Reloading to see the current answer.';
const ALREADY_CHANGED_MESSAGE =
  'Already changed, reload to see the current answer.';
const UNEXPECTED_RESPONSE_MESSAGE = 'Unexpected action response.';

export async function settleAnswersAction(
  input: SettleAnswersInput
): Promise<QuestionActionResult> {
  const { supabase } = await requireUser();
  const { data, error } = await supabase.rpc('settle_answers', {
    p_keep_id: input.keepId,
    p_other_id: input.otherId,
    p_mode: input.mode,
    p_keep_status: input.keepStatus,
    p_other_status: input.otherStatus,
    p_keep_answer: input.keepAnswer,
    p_other_answer: input.otherAnswer,
  });

  revalidatePath(KNOWLEDGE_PATH);
  revalidatePath(QUESTIONS_PATH);

  if (error) {
    if (error.code === STALE_VALUE_SQLSTATE) {
      return { outcome: 'stale', message: STALE_ANSWER_MESSAGE };
    }
    return { outcome: 'error', message: error.message };
  }

  if (data === 'settled') {
    if (input.confirmedNow) {
      return {
        outcome: 'ok',
        message:
          input.mode === 'keep'
            ? 'Kept and confirmed this answer. Buyers now get it.'
            : 'Marked still correct and confirmed this answer. Buyers now get it.',
      };
    }
    return {
      outcome: 'ok',
      message:
        input.mode === 'keep'
          ? 'Kept this answer and stopped using the other.'
          : 'Marked still correct and cleared the conflict.',
    };
  }
  if (data === 'handled') {
    return { outcome: 'handled', message: ALREADY_CHANGED_MESSAGE };
  }
  return { outcome: 'error', message: UNEXPECTED_RESPONSE_MESSAGE };
}
