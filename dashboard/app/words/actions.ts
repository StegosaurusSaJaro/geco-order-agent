'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';

export type WordDecisionOutcome = 'approved' | 'dismissed' | 'handled' | 'error';

export type WordDecisionResult = {
  outcome: WordDecisionOutcome;
  message: string;
};

type Supabase = Awaited<ReturnType<typeof requireUser>>['supabase'];

type ResolvedWordOutcome = Exclude<WordDecisionOutcome, 'error'>;

type WordDecision =
  | { decision: 'approve'; sku: string }
  | { decision: 'dismiss' };

type CheckedWordRow = {
  id: number;
  word: string;
  offered_skus: string[];
  chosen_sku: string | null;
};

type WordAccountRow = {
  word: string;
  customer_id: string;
  sku: string;
};

const ID_CHUNK_SIZE = 100;

const CHECK_FAILED_MESSAGE =
  'Could not check the product, so nothing was approved. Reload and try again.';
const NOT_OFFERED_MESSAGE =
  'That product was not offered for this word, so nothing was approved. Reload and try again.';
const INACTIVE_MESSAGE =
  'That product is not active, so nothing was approved. Reload and pick another.';

const OUTCOME_MESSAGES: Record<ResolvedWordOutcome, string> = {
  approved: 'Approved',
  dismissed: 'Closed without teaching the bot',
  handled: 'Already handled',
};

function isResolvedOutcome(value: unknown): value is ResolvedWordOutcome {
  return value === 'approved' || value === 'dismissed' || value === 'handled';
}

function wordKey(word: string): string {
  return word.trim().toLowerCase();
}

async function readWordRows(
  supabase: Supabase,
  ids: number[]
): Promise<CheckedWordRow[] | null> {
  const wanted = [...new Set(ids)];
  const rows: CheckedWordRow[] = [];
  for (let start = 0; start < wanted.length; start += ID_CHUNK_SIZE) {
    const { data, error } = await supabase
      .from('word_log')
      .select('id, word, offered_skus, chosen_sku')
      .in('id', wanted.slice(start, start + ID_CHUNK_SIZE));
    if (error) return null;
    rows.push(...((data ?? []) as unknown as CheckedWordRow[]));
  }
  return rows.length === wanted.length ? rows : null;
}

async function approvalRefusal(
  supabase: Supabase,
  ids: number[],
  sku: string
): Promise<string | null> {
  const rows = await readWordRows(supabase, ids);
  if (!rows || new Set(rows.map((row) => wordKey(row.word))).size !== 1) {
    return CHECK_FAILED_MESSAGE;
  }
  const offered = rows.some(
    (row) => row.chosen_sku === sku || row.offered_skus.includes(sku)
  );
  if (!offered) return NOT_OFFERED_MESSAGE;

  const { data, error } = await supabase
    .from('products')
    .select('sku, active')
    .in('sku', [sku]);
  if (error) return CHECK_FAILED_MESSAGE;
  const products = (data ?? []) as unknown as { sku: string; active: boolean }[];
  return products.some((product) => product.sku === sku && product.active)
    ? null
    : INACTIVE_MESSAGE;
}

async function dismissedMessage(supabase: Supabase, ids: number[]): Promise<string> {
  const unchecked =
    'Closed for review only. Anything the bot already learned was not removed.';
  const rows = await readWordRows(supabase, ids);
  if (!rows) return unchecked;

  const words = [...new Set(rows.map((row) => wordKey(row.word)))];
  const [aliasesRes, accountsRes, customersCountRes] = await Promise.all([
    supabase.from('learned_aliases').select('word').in('word', words),
    supabase.rpc('word_accounts', { p_words: words }),
    supabase.from('customers').select('id', { count: 'exact', head: true }),
  ]);
  if (aliasesRes.error || accountsRes.error || customersCountRes.error) return unchecked;

  const learned = ((aliasesRes.data ?? []) as unknown as { word: string }[]).filter(
    (alias) => words.includes(wordKey(alias.word))
  );
  const accountRows = ((accountsRes.data ?? []) as unknown as WordAccountRow[]).filter(
    (row) => words.includes(wordKey(row.word))
  );
  if (learned.length === 0 && accountRows.length === 0) {
    return OUTCOME_MESSAGES.dismissed;
  }

  const accounts = new Set(accountRows.map((row) => row.customer_id));
  if (accounts.size === 0) {
    return 'Closed for review only. The bot is not using this word for any Account.';
  }

  const totalAccounts = customersCountRes.count;
  const who =
    accounts.size === 1
      ? '1 Account'
      : totalAccounts !== null && accounts.size === totalAccounts
        ? 'every Account'
        : `${accounts.size} Accounts`;
  return `Closed for review only. Nothing learned was removed: the bot still uses this word for ${who}.`;
}

async function reviewWordLogs(
  supabase: Supabase,
  ids: number[],
  choice: WordDecision
): Promise<WordDecisionResult> {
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
  const { supabase } = await requireUser();
  const refusal = await approvalRefusal(supabase, ids, sku);
  if (refusal) return { outcome: 'error', message: refusal };
  return reviewWordLogs(supabase, ids, { decision: 'approve', sku });
}

export async function dismissWordAction(ids: number[]): Promise<WordDecisionResult> {
  const { supabase } = await requireUser();
  const message = await dismissedMessage(supabase, ids);
  const result = await reviewWordLogs(supabase, ids, { decision: 'dismiss' });
  return result.outcome === 'dismissed' ? { ...result, message } : result;
}
