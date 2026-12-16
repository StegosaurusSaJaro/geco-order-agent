'use server';

import { revalidatePath } from 'next/cache';
import { requireUser } from '@/lib/supabase';

export type SupplierActionResult = { ok: true; status: string } | { ok: false; error: string };

export async function reviewSupplierOrder(
  orderId: number,
  decision: 'approve' | 'reject',
  lines: { sku: string; packs: number }[] | null,
): Promise<SupplierActionResult> {
  const { supabase } = await requireUser();
  const { data, error } = await supabase.rpc('review_supplier_order', {
    p_order_id: orderId,
    p_decision: decision,
    p_lines: decision === 'approve' ? lines : null,
  });
  revalidatePath('/team');
  if (error) return { ok: false, error: error.message };
  return { ok: true, status: String(data ?? '') };
}

export async function receiveSupplierOrder(
  orderId: number,
  lines: { sku: string; qty: number }[],
): Promise<SupplierActionResult> {
  const { supabase } = await requireUser();
  const { data, error } = await supabase.rpc('receive_supplier_order', {
    p_order_id: orderId,
    p_lines: lines,
  });
  revalidatePath('/team');
  if (error) return { ok: false, error: error.message };
  return { ok: true, status: String(data ?? '') };
}
