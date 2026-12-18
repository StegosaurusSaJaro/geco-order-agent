'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';

export type TeamActionResult = { ok: true; goalId: number } | { ok: false; error: string };
export type ChangeCardOutcome = 'Done' | 'Stale' | 'Refused' | 'Cancelled';
export type ChangeCardDbStatus = 'pending' | 'done' | 'stale' | 'refused' | 'cancelled';
export type ChangeCardStatusEntry = { status: ChangeCardDbStatus; reason: string | null };
export type ApplyChangeCardResult =
  | { ok: true; result: ChangeCardOutcome; reason: string }
  | { ok: false; error: string };
export type ChangeCardStatusesResult =
  | { ok: true; statuses: Record<number, ChangeCardStatusEntry> }
  | { ok: false; error: string };

const CHANGE_CARD_OUTCOMES = new Set<ChangeCardOutcome>(['Done', 'Stale', 'Refused', 'Cancelled']);
const CHANGE_CARD_STATUSES = new Set<ChangeCardDbStatus>(['pending', 'done', 'stale', 'refused', 'cancelled']);

export async function askTeamAction(text: string): Promise<TeamActionResult> {
  const trimmed = text.trim();
  if (!trimmed) return { ok: false, error: 'Write a message first.' };
  const { supabase } = await requireUser();
  const { data, error } = await supabase.rpc('create_goal', { p_kind: 'question', p_staff_text: trimmed });
  revalidatePath('/team');
  if (error) return { ok: false, error: error.message };
  return { ok: true, goalId: Number(data) };
}

export async function askSuggestedQuestionAction(question: string): Promise<TeamActionResult> {
  const trimmed = question.trim();
  if (!trimmed) return { ok: false, error: 'Write a message first.' };
  const { supabase } = await requireUser();
  const { data, error } = await supabase.rpc('create_goal', {
    p_kind: 'question',
    p_staff_text: trimmed,
    p_suggested_question: trimmed,
  });
  revalidatePath('/team');
  if (error) return { ok: false, error: error.message };
  return { ok: true, goalId: Number(data) };
}

export async function startGoalAction(text: string, pickedItems: string[]): Promise<TeamActionResult> {
  const trimmed = text.trim();
  const items = pickedItems.map((item) => item.trim()).filter(Boolean);
  if (items.length === 0) return { ok: false, error: 'Select at least one item.' };
  const { supabase } = await requireUser();
  const { data, error } = await supabase.rpc('create_goal', {
    p_kind: 'goal',
    p_staff_text: trimmed || 'Do all',
    p_suggested_question: null,
    p_picked_items: items,
  });
  revalidatePath('/team');
  if (error) return { ok: false, error: error.message };
  return { ok: true, goalId: Number(data) };
}

async function runChangeCardRpc(
  rpcName: 'apply_change_card' | 'cancel_change_card',
  cardId: number,
): Promise<ApplyChangeCardResult> {
  if (!Number.isSafeInteger(cardId) || cardId <= 0) {
    return { ok: false, error: 'Invalid change card.' };
  }
  const { supabase } = await requireUser();
  const { data, error } = await supabase.rpc(rpcName, { p_card_id: cardId });
  revalidatePath('/team');
  if (error) return { ok: false, error: error.message };
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    return { ok: false, error: 'Unexpected response.' };
  }
  const payload = data as Record<string, unknown>;
  const result = payload.result;
  if (typeof result !== 'string' || !CHANGE_CARD_OUTCOMES.has(result as ChangeCardOutcome)) {
    return { ok: false, error: 'Unexpected response.' };
  }
  return {
    ok: true,
    result: result as ChangeCardOutcome,
    reason: typeof payload.reason === 'string' ? payload.reason : '',
  };
}

export async function applyChangeCardAction(cardId: number): Promise<ApplyChangeCardResult> {
  return runChangeCardRpc('apply_change_card', cardId);
}

export async function cancelChangeCardAction(cardId: number): Promise<ApplyChangeCardResult> {
  return runChangeCardRpc('cancel_change_card', cardId);
}

export async function getChangeCardStatusesAction(cardIds: number[]): Promise<ChangeCardStatusesResult> {
  const validIds = Array.isArray(cardIds)
    ? Array.from(new Set(cardIds.filter((id) => Number.isSafeInteger(id) && id > 0)))
    : [];
  if (validIds.length === 0) return { ok: true, statuses: {} };
  const { supabase } = await requireUser();
  const { data, error } = await supabase
    .from('change_cards')
    .select('id, status, reason')
    .in('id', validIds);
  if (error) return { ok: false, error: error.message };
  const statuses: Record<number, ChangeCardStatusEntry> = {};
  for (const row of (data ?? []) as Array<{ id: number; status: string; reason: string | null }>) {
    if (CHANGE_CARD_STATUSES.has(row.status as ChangeCardDbStatus)) {
      statuses[row.id] = {
        status: row.status as ChangeCardDbStatus,
        reason: row.reason ?? null,
      };
    }
  }
  return { ok: true, statuses };
}
