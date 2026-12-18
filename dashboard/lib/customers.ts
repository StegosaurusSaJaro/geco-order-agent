import type { SupabaseClient } from '@supabase/supabase-js';
import { one } from '@/lib/format';

export const PLACED_STATUSES = ['confirmed', 'fulfilled'] as const;

const FETCH_PAGE_SIZE = 500;
const PLACED_SET = new Set<string>(PLACED_STATUSES);

type TierJoin = { name: string } | { name: string }[] | null;

type RawCustomerRow = {
  id: string;
  name: string;
  kind: string;
  created_at: string;
  tiers: TierJoin;
};

export type CustomerOrderStat = {
  customer_id: string;
  status: string;
  total: number | string;
  currency: string;
  created_at: string;
};

export type CustomerSummary = {
  id: string;
  name: string;
  kind: string;
  tier_name: string;
  created_at: string;
  placed_count: number;
  total_spent: number;
  currency: string;
  last_order_at: string | null;
};

function toNumber(value: number | string | null | undefined): number {
  const numeric = Number(value ?? 0);
  return Number.isFinite(numeric) ? numeric : 0;
}

function roundMoney(value: number): number {
  return Math.round(value * 100) / 100;
}

export function isPlaced(status: string): boolean {
  return PLACED_SET.has(status);
}

export function summarizeCustomers(
  customers: { id: string; name: string; kind: string; tier_name: string; created_at: string }[],
  orders: CustomerOrderStat[]
): CustomerSummary[] {
  const byCustomer = new Map<string, { count: number; spent: number; currency: string; last: string | null }>();
  for (const order of orders) {
    if (!isPlaced(order.status)) continue;
    const entry = byCustomer.get(order.customer_id) ?? {
      count: 0,
      spent: 0,
      currency: order.currency,
      last: null,
    };
    entry.count += 1;
    entry.spent = roundMoney(entry.spent + toNumber(order.total));
    if (!entry.last || Date.parse(order.created_at) > Date.parse(entry.last)) {
      entry.last = order.created_at;
    }
    byCustomer.set(order.customer_id, entry);
  }

  return customers
    .map((customer) => {
      const stats = byCustomer.get(customer.id);
      return {
        ...customer,
        placed_count: stats?.count ?? 0,
        total_spent: stats?.spent ?? 0,
        currency: stats?.currency ?? 'USD',
        last_order_at: stats?.last ?? null,
      };
    })
    .sort(
      (a, b) =>
        b.placed_count - a.placed_count ||
        b.total_spent - a.total_spent ||
        a.name.localeCompare(b.name)
    );
}

export async function fetchCustomerSummaries(
  supabase: SupabaseClient
): Promise<{ customers: CustomerSummary[]; error: string | null }> {
  const rawCustomers: RawCustomerRow[] = [];
  for (let offset = 0; ; offset += FETCH_PAGE_SIZE) {
    const customersRes = await supabase
      .from('customers')
      .select('id, name, kind, created_at, tiers(name)')
      .order('name', { ascending: true })
      .order('id', { ascending: true })
      .range(offset, offset + FETCH_PAGE_SIZE - 1);
    if (customersRes.error) {
      return { customers: [], error: customersRes.error.message };
    }
    const page = (customersRes.data ?? []) as unknown as RawCustomerRow[];
    rawCustomers.push(...page);
    if (page.length < FETCH_PAGE_SIZE) break;
  }

  const orders: CustomerOrderStat[] = [];
  for (let offset = 0; ; offset += FETCH_PAGE_SIZE) {
    const ordersRes = await supabase
      .from('orders')
      .select('customer_id, status, total, currency, created_at')
      .in('status', [...PLACED_STATUSES])
      .order('id', { ascending: true })
      .range(offset, offset + FETCH_PAGE_SIZE - 1);
    if (ordersRes.error) {
      return { customers: [], error: ordersRes.error.message };
    }
    const page = (ordersRes.data ?? []) as CustomerOrderStat[];
    orders.push(...page);
    if (page.length < FETCH_PAGE_SIZE) break;
  }

  const customers = rawCustomers.map((row) => ({
    id: row.id,
    name: row.name,
    kind: row.kind,
    tier_name: one(row.tiers)?.name ?? '—',
    created_at: row.created_at,
  }));

  return { customers: summarizeCustomers(customers, orders), error: null };
}
