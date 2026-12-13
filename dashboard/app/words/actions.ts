'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';

export type WordDecisionOutcome = 'approved' | 'dismissed' | 'handled' | 'error';

export type WordDecisionResult = {
  outcome: WordDecisionOutcome;
  message: string;
};

type ResolvedWordOutcome = Exclude<WordDecisionOutcome, 'error'>;

type WordDecision =
  | { decision: 'approve'; sku: string }
  | { decision: 'dismiss' };

const OUTCOME_MESSAGES: Record<ResolvedWordOutcome, string> = {
  approved: 'Approved',
  dismissed: 'Closed without teaching the bot',
  handled: 'Already handled',
};

function isResolvedOutcome(value: unknown): value is ResolvedWordOutcome {
  return value === 'approved' || value === 'dismissed' || value === 'handled';
}

async function reviewWordLogs(
  ids: number[],
  choice: WordDecision
): Promise<WordDecisionResult> {
  const { supabase } = await requireUser();
  let outcome: ResolvedWordOutcome = 'handled';
  let failure: string | null = null;

  for (const id of ids) {
    const { data, error } = await supabase.rpc('review_word', {
      p_word_log_id: id,
      p_decision: choice.decision,
      p_sku: choice.decision === 'approve' ? choice.sku : null,
    });

    if (error) {
      failure = error.message;
      break;
    }
    if (!isResolvedOutcome(data)) {
      failure = 'Unexpected decision response.';
      break;
    }
    if (data !== 'handled') {
      outcome = data;
    }
  }

  revalidatePath('/words');

  if (failure) {
    return { outcome: 'error', message: failure };
  }

  return { outcome, message: OUTCOME_MESSAGES[outcome] };
}

export async function approveWordAction(
  ids: number[],
  sku: string
): Promise<WordDecisionResult> {
  return reviewWordLogs(ids, { decision: 'approve', sku });
}

export async function dismissWordAction(ids: number[]): Promise<WordDecisionResult> {
  return reviewWordLogs(ids, { decision: 'dismiss' });
}
