'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';

export type SaveOfferResult = {
  status: 'saved' | 'error';
  message: string;
};

const MANILA_OFFSET = '+08:00';
const DAY_START_TIME = '00:00:00';
const DAY_END_TIME = '23:59:59';
const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

export async function saveOfferAction(input: {
  sku: string;
  discountPct: string;
  startsOn: string;
  endsOn: string;
}): Promise<SaveOfferResult> {
  if (!DATE_PATTERN.test(input.startsOn) || !DATE_PATTERN.test(input.endsOn)) {
    return { status: 'error', message: 'Choose a start date and an end date.' };
  }

  const { supabase } = await requireUser();
  const { error } = await supabase.rpc('save_offer', {
    p_sku: input.sku,
    p_discount_pct: input.discountPct.trim(),
    p_starts_at: `${input.startsOn}T${DAY_START_TIME}${MANILA_OFFSET}`,
    p_ends_at: `${input.endsOn}T${DAY_END_TIME}${MANILA_OFFSET}`,
  });

  if (error) {
    return { status: 'error', message: error.message };
  }

  revalidatePath('/offers');

  return { status: 'saved', message: 'Offer saved' };
}
