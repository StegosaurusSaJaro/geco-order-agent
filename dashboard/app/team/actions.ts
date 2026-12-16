'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';

export type TeamActionResult = { ok: true; goalId: number } | { ok: false; error: string };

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
