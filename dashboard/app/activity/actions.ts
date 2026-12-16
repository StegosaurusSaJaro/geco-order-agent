'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';

export type PauseActionResult = { ok: true; paused: boolean } | { ok: false; error: string };

export async function setAgentsPausedAction(paused: boolean): Promise<PauseActionResult> {
  if (typeof paused !== 'boolean') {
    return { ok: false, error: 'Invalid paused value.' };
  }
  const { supabase } = await requireUser();
  const { error } = await supabase.rpc('set_agents_paused', { p_paused: paused });
  if (error) {
    return { ok: false, error: error.message };
  }
  revalidatePath('/activity');
  revalidatePath('/team');
  return { ok: true, paused };
}
