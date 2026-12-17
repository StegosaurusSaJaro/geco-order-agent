import Link from 'next/link';
import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { LiveRefresh } from '@/components/LiveRefresh';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Card } from '@/components/ui/card';
import { parsePage } from '@/lib/pagination';
import { getSupabaseConfig, requireUser } from '@/lib/supabase';
import { SupplierOrderCard, type SupplierOrderLineView, type SupplierOrderView } from '../team/SupplierOrderCard';
import { PastOrders, type PastSupplierOrder } from './PastOrders';

export const dynamic = 'force-dynamic';

const MS_PER_DAY = 86_400_000;
const manilaDateFormat = new Intl.DateTimeFormat('en-US', {
  timeZone: 'Asia/Manila',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

type SupplierOrderRow = {
  id: number;
  job_id: number;
  supplier: string | null;
  status: 'waiting' | 'rejected' | 'sent' | 'received';
  created_at: string;
  decided_at: string | null;
  received_at: string | null;
};

type SupplierOrderLineRow = {
  supplier_order_id: number;
  sku: string;
  pack_size: number;
  drafted_packs: number;
  approved_packs: number | null;
  received_qty: number | string | null;
};

type ProductRow = { sku: string; name: string; cost: number | string | null; supplier_days: number | string | null };
type JobRow = { id: number; reason: string | null; result: unknown };
type ActiveOrderItem = { order: SupplierOrderRow; view: SupplierOrderView; reason: string | null; daysLate: number | null };

function toFiniteOrNull(value: unknown): number | null {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

function toManilaDay(ms: number): number | null {
  if (!Number.isFinite(ms)) return null;
  const parts = manilaDateFormat.formatToParts(new Date(ms));
  const year = Number(parts.find((p) => p.type === 'year')?.value);
  const month = Number(parts.find((p) => p.type === 'month')?.value);
  const day = Number(parts.find((p) => p.type === 'day')?.value);
  if (!Number.isFinite(year) || !Number.isFinite(month) || !Number.isFinite(day)) return null;
  return Math.floor(Date.UTC(year, month - 1, day) / MS_PER_DAY);
}

function getDaysLate(order: SupplierOrderRow, lines: SupplierOrderLineRow[], productBySku: Map<string, ProductRow>, nowManilaDay: number | null): number | null {
  if (order.status !== 'sent' || !order.decided_at || nowManilaDay === null) return null;
  const decidedManilaDay = toManilaDay(new Date(order.decided_at).getTime());
  if (decidedManilaDay === null) return null;
  const days = lines.map((l) => toFiniteOrNull(productBySku.get(l.sku)?.supplier_days)).filter((d): d is number => d !== null);
  if (days.length === 0) return null;
  const expectedManilaDay = decidedManilaDay + Math.max(...days);
  return nowManilaDay > expectedManilaDay ? nowManilaDay - expectedManilaDay : null;
}

function OrderGroup({ title, emptyText, items, showStatus }: { title: string; emptyText: string; items: ActiveOrderItem[]; showStatus: boolean }) {
  return (
    <section className="space-y-3">
      <div className="flex items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold text-foreground">{title}</h2>
        <span className="text-xs text-muted-foreground tabular-nums">{items.length}</span>
      </div>
      {items.length === 0 ? (
        <Card className="px-4 py-8 text-center text-sm text-muted-foreground">{emptyText}</Card>
      ) : (
        <div className="space-y-4">
          {items.map(({ order, view, reason, daysLate }) => (
            <div key={order.id} className="space-y-1">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold tabular-nums">Order #{order.id}</span>
                  {showStatus ? (
                    daysLate !== null ? (
                      <Badge variant="outline" className="border-amber-500/40 bg-amber-500/10 font-medium text-amber-700 dark:text-amber-400">
                        {daysLate}d late
                      </Badge>
                    ) : (
                      <Badge variant="outline" className="font-medium">Needs approval</Badge>
                    )
                  ) : null}
                </div>
                <Link href="/team" className="text-xs font-medium text-primary hover:underline">Open in chat</Link>
              </div>
              {showStatus && reason ? <p className="text-xs text-muted-foreground">{reason}</p> : null}
              <SupplierOrderCard order={view} isLate={daysLate !== null} />
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

export default async function SupplierOrdersPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { supabase, user } = await requireUser();
  const requestedPage = parsePage(await searchParams);

  const [ordersRes, linesRes, productsRes, jobsRes] = await Promise.all([
    supabase.from('supplier_orders').select('id, job_id, supplier, status, created_at, decided_at, received_at').order('created_at', { ascending: false }).order('id', { ascending: false }),
    supabase.from('supplier_order_lines').select('supplier_order_id, sku, pack_size, drafted_packs, approved_packs, received_qty'),
    supabase.from('products').select('sku, name, cost, supplier_days'),
    supabase.from('jobs').select('id, reason, result'),
  ]);

  const queryError = ordersRes.error?.message ?? linesRes.error?.message ?? productsRes.error?.message ?? jobsRes.error?.message ?? null;
  const productBySku = new Map(((productsRes.data ?? []) as ProductRow[]).map((p) => [p.sku, p]));
  const jobById = new Map(((jobsRes.data ?? []) as JobRow[]).map((j) => [j.id, j]));
  const linesByOrder = new Map<number, SupplierOrderLineRow[]>();
  for (const line of (linesRes.data ?? []) as SupplierOrderLineRow[]) {
    const bucket = linesByOrder.get(line.supplier_order_id) ?? [];
    bucket.push(line);
    linesByOrder.set(line.supplier_order_id, bucket);
  }

  const nowManilaDay = toManilaDay(Date.now());
  const needsYou: ActiveOrderItem[] = [];
  const onTheWay: ActiveOrderItem[] = [];
  const pastRaw: (PastSupplierOrder & { sortMs: number })[] = [];

  for (const order of (ordersRes.data ?? []) as SupplierOrderRow[]) {
    const job = jobById.get(order.job_id) ?? null;
    const jobResult = job?.result && typeof job.result === 'object' ? (job.result as Record<string, unknown>) : null;
    const rawLines = linesByOrder.get(order.id) ?? [];
    const lines: SupplierOrderLineView[] = rawLines.map((line) => {
      const product = productBySku.get(line.sku);
      const match = jobResult !== null && jobResult.sku === line.sku;
      return {
        sku: line.sku,
        name: product?.name ?? line.sku,
        cost: toFiniteOrNull(product?.cost),
        packSize: line.pack_size,
        draftedPacks: line.drafted_packs,
        approvedPacks: line.approved_packs,
        receivedQty: toFiniteOrNull(line.received_qty),
        expectedSales: match ? toFiniteOrNull(jobResult.expected_sales) : null,
        stockQty: match ? toFiniteOrNull(jobResult.stock_qty) : null,
        onTheWayQty: match ? toFiniteOrNull(jobResult.on_the_way_qty) : null,
      };
    });

    if (order.status === 'received' || order.status === 'rejected') {
      const closedAt = order.received_at ?? order.decided_at ?? order.created_at;
      const sortMs = new Date(closedAt).getTime();
      pastRaw.push({ id: order.id, supplier: order.supplier, status: order.status, closedAt, lines, sortMs: Number.isFinite(sortMs) ? sortMs : 0 });
      continue;
    }

    const view: SupplierOrderView = { id: order.id, jobId: order.job_id, supplier: order.supplier, status: order.status, lines };
    const daysLate = getDaysLate(order, rawLines, productBySku, nowManilaDay);
    if (order.status === 'waiting' || daysLate !== null) {
      needsYou.push({ order, view, reason: job?.reason ?? null, daysLate });
    } else if (order.status === 'sent') {
      onTheWay.push({ order, view, reason: job?.reason ?? null, daysLate: null });
    }
  }

  pastRaw.sort((a, b) => b.sortMs - a.sortMs || b.id - a.id);
  const pastOrders: PastSupplierOrder[] = pastRaw.map(({ sortMs: _sortMs, ...rest }) => rest);

  return (
    <>
      <LiveRefresh {...getSupabaseConfig()} channelName="supplier-orders" subscriptions={[{ table: 'supplier_orders', event: '*' }]} />
      <AppShell email={user.email} active="supplier-orders" breadcrumb={[{ label: 'Supplier orders' }]}>
        <div>
          <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">Supplier orders</h1>
          <p className="mt-0.5 text-sm text-muted-foreground">Approve restock drafts, track deliveries on the way, and log what arrived.</p>
        </div>
        {queryError ? (
          <Alert variant="destructive">
            <AlertCircle className="size-4" />
            <AlertDescription>Failed to load supplier orders: {queryError}</AlertDescription>
          </Alert>
        ) : null}
        <OrderGroup title="Needs you" emptyText="Nothing is waiting or late." items={needsYou} showStatus />
        <OrderGroup title="On the way" emptyText="Nothing is on the way." items={onTheWay} showStatus={false} />
        <section className="space-y-3">
          <div className="flex items-baseline justify-between gap-2">
            <h2 className="text-sm font-semibold text-foreground">Past orders</h2>
            <span className="text-xs text-muted-foreground tabular-nums">{pastOrders.length}</span>
          </div>
          <PastOrders orders={pastOrders} requestedPage={requestedPage} />
        </section>
        <p className="text-xs text-muted-foreground">No real supplier is contacted in this version. Staff place the order themselves.</p>
      </AppShell>
    </>
  );
}
