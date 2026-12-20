'use client';

import { useEffect, useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { formatCurrency } from '@/lib/format';
import { useRouterNudge } from '@/lib/useRouterNudge';
import { receiveSupplierOrder, reviewSupplierOrder } from './supplier-actions';

export type SupplierOrderLineView = {
  sku: string;
  name: string;
  cost: number | null;
  packSize: number;
  draftedPacks: number;
  approvedPacks: number | null;
  receivedQty: number | null;
  expectedSales: number | null;
  stockQty: number | null;
  onTheWayQty: number | null;
};

export type SupplierOrderView = {
  id: number;
  jobId: number;
  supplier: string | null;
  status: 'waiting' | 'rejected' | 'sent' | 'received';
  lines: SupplierOrderLineView[];
};

const round2 = (value: number) => Math.round(value * 100) / 100;
const formatQty = (value: number) => String(round2(value));
const packLabel = (packs: number) => `${packs} ${packs === 1 ? 'pack' : 'packs'}`;

function buildInitialPacks(lines: SupplierOrderLineView[]): Record<string, number> {
  return Object.fromEntries(lines.map((line) => [line.sku, line.draftedPacks]));
}

function buildInitialReceived(lines: SupplierOrderLineView[]): Record<string, string> {
  return Object.fromEntries(
    lines.map((line) => [line.sku, formatQty((line.approvedPacks ?? line.draftedPacks) * line.packSize)]),
  );
}

export function SupplierOrderCard({ order, isLate = false }: { order: SupplierOrderView; isLate?: boolean }) {
  const router = useRouter();
  const [packsBySku, setPacksBySku] = useState<Record<string, number>>(() => buildInitialPacks(order.lines));
  const [counting, setCounting] = useState(false);
  const [receivedBySku, setReceivedBySku] = useState<Record<string, string>>(() => buildInitialReceived(order.lines));
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  const linesKey = order.lines
    .map((l) => `${l.sku}:${l.draftedPacks}:${l.approvedPacks ?? ''}:${l.receivedQty ?? ''}`)
    .join('|');
  const nudgeUntilServerDataArrives = useRouterNudge([order.status, linesKey], pending);

  useEffect(() => {
    setPacksBySku(buildInitialPacks(order.lines));
    setReceivedBySku(buildInitialReceived(order.lines));
    if (order.status !== 'sent') setCounting(false);
  }, [order.id, order.status, linesKey]);

  useEffect(() => {
    setError(null);
  }, [order.id, order.status]);

  const updatePacks = (sku: string, delta: number) => {
    setPacksBySku((prev) => ({ ...prev, [sku]: Math.max(0, (prev[sku] ?? 0) + delta) }));
  };

  const allZero = order.lines.every((line) => (packsBySku[line.sku] ?? 0) === 0);

  const lineTotal = (line: SupplierOrderLineView): number | null => {
    if (line.cost === null) return null;
    if (order.status === 'waiting') return (packsBySku[line.sku] ?? line.draftedPacks) * line.packSize * line.cost;
    if (order.status === 'sent') {
      if (counting) {
        const parsed = Number(receivedBySku[line.sku] ?? '');
        return (Number.isFinite(parsed) && parsed >= 0 ? parsed : 0) * line.cost;
      }
      return (line.approvedPacks ?? line.draftedPacks) * line.packSize * line.cost;
    }
    if (order.status === 'received') return (line.receivedQty ?? 0) * line.cost;
    return line.draftedPacks * line.packSize * line.cost;
  };

  const lineTotals = order.lines.map((line) => lineTotal(line));
  const totalCost = lineTotals.some((t) => t === null) ? null : lineTotals.reduce<number>((sum, t) => sum + t!, 0);
  const totalLabel = totalCost === null ? 'Total unknown' : formatCurrency(totalCost);

  const handleReview = (decision: 'approve' | 'reject') => {
    startTransition(async () => {
      setError(null);
      const payload = decision === 'approve' ? order.lines.map((l) => ({ sku: l.sku, packs: packsBySku[l.sku] ?? 0 })) : null;
      const res = await reviewSupplierOrder(order.id, decision, payload);
      if (res.ok) {
        router.refresh();
        nudgeUntilServerDataArrives();
      } else setError(res.error);
    });
  };

  const handleAddToStock = () => {
    const parsedLines: { sku: string; qty: number }[] = [];
    for (const line of order.lines) {
      const raw = (receivedBySku[line.sku] ?? '').trim();
      const num = raw === '' ? NaN : Number(raw);
      if (!Number.isFinite(num) || num < 0) {
        setError(`Enter a valid non-negative amount for ${line.name}.`);
        return;
      }
      parsedLines.push({ sku: line.sku, qty: round2(num) });
    }
    startTransition(async () => {
      setError(null);
      const res = await receiveSupplierOrder(order.id, parsedLines);
      if (res.ok) {
        setCounting(false);
        router.refresh();
        nudgeUntilServerDataArrives();
      } else {
        setError(res.error);
      }
    });
  };

  return (
    <div className="mt-2 overflow-hidden rounded-lg border border-border bg-card">
      {order.supplier ? (
        <div className="border-b border-border bg-muted/30 px-3 py-1.5 text-xs font-medium text-muted-foreground">
          {order.supplier}
        </div>
      ) : null}
      <div className="divide-y divide-border">
        {order.lines.map((line) => {
          const packs = packsBySku[line.sku] ?? line.draftedPacks;
          const approved = line.approvedPacks ?? line.draftedPacks;
          const hasExpectations = line.expectedSales !== null && line.stockQty !== null && line.onTheWayQty !== null;
          const short = hasExpectations ? round2(line.expectedSales! - line.stockQty! - line.onTheWayQty! - packs * line.packSize) : 0;

          return (
            <div key={line.sku} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5">
              <div className="min-w-0 flex-1 basis-36 space-y-0.5">
                <p className="break-words text-sm font-medium text-foreground">{line.name}</p>
                {order.status === 'waiting' && hasExpectations ? (
                  short > 0 ? (
                    <p className="break-words text-xs font-medium text-destructive">{formatQty(short)} short of expected sales</p>
                  ) : (
                    <p className="break-words text-xs text-muted-foreground">
                      {formatQty(line.stockQty!)} left, about {formatQty(line.expectedSales!)} expected to sell. Packs of {line.packSize}
                    </p>
                  )
                ) : null}
                {order.status === 'sent' && counting ? (
                  <p className="break-words text-xs text-muted-foreground">{packLabel(approved)} ordered</p>
                ) : null}
              </div>

              <div className="flex items-center gap-3">
                {order.status === 'waiting' ? (
                  <div className="inline-flex items-center gap-1.5" role="group" aria-label={`Packs of ${line.name}`}>
                    <Button type="button" variant="outline" size="icon-xs" disabled={pending || packs <= 0} onClick={() => updatePacks(line.sku, -1)} aria-label={`Less ${line.name}`}>
                      −
                    </Button>
                    <output className="min-w-[3.75rem] text-center text-sm font-medium tabular-nums">{packLabel(packs)}</output>
                    <Button type="button" variant="outline" size="icon-xs" disabled={pending} onClick={() => updatePacks(line.sku, 1)} aria-label={`More ${line.name}`}>
                      +
                    </Button>
                  </div>
                ) : order.status === 'sent' && counting ? (
                  <Input
                    type="number"
                    min={0}
                    step="0.01"
                    inputMode="decimal"
                    disabled={pending}
                    aria-label={`Received quantity for ${line.name}`}
                    value={receivedBySku[line.sku] ?? ''}
                    onChange={(e) => setReceivedBySku((prev) => ({ ...prev, [line.sku]: e.target.value }))}
                    className="h-8 w-24 text-right tabular-nums"
                  />
                ) : order.status === 'sent' ? (
                  <span className="text-sm font-medium tabular-nums">{packLabel(approved)}</span>
                ) : order.status === 'received' ? (
                  <span className="text-sm font-medium tabular-nums">{formatQty(line.receivedQty ?? 0)}</span>
                ) : (
                  <span className="text-sm font-medium tabular-nums text-muted-foreground">{packLabel(line.draftedPacks)}</span>
                )}

                {(() => {
                  const lineCost = lineTotal(line);
                  return lineCost === null ? (
                    <span className="min-w-[4.5rem] text-right text-xs text-muted-foreground">No cost on file</span>
                  ) : (
                    <span className="min-w-[4.5rem] text-right text-sm font-medium tabular-nums">{formatCurrency(lineCost)}</span>
                  );
                })()}
              </div>
            </div>
          );
        })}
      </div>

      <div className="space-y-1.5 border-t border-border bg-muted/40 px-3 py-2.5">
        {order.status === 'waiting' ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-baseline gap-2">
              <strong className="text-sm tabular-nums">{totalLabel}</strong>
              <span className="text-xs text-muted-foreground">No real supplier is contacted</span>
            </div>
            <div className="flex items-center gap-2">
              <Button type="button" size="sm" disabled={pending || allZero} onClick={() => handleReview('approve')}>
                {pending ? 'Approving…' : 'Approve'}
              </Button>
              <Button type="button" variant="outline" size="sm" disabled={pending} onClick={() => handleReview('reject')}>
                Reject
              </Button>
            </div>
          </div>
        ) : order.status === 'sent' && counting ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground">Enter what actually came. Use 0 if nothing did.</span>
            <div className="flex items-center gap-2">
              <Button type="button" size="sm" disabled={pending} onClick={handleAddToStock}>
                {pending ? 'Adding…' : 'Add to stock'}
              </Button>
              <Button type="button" variant="outline" size="sm" disabled={pending} onClick={() => { setError(null); setCounting(false); }}>
                Cancel
              </Button>
            </div>
          </div>
        ) : order.status === 'sent' ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-baseline gap-2">
              <strong className="text-sm tabular-nums">{totalLabel}</strong>
              {isLate ? (
                <span className="text-xs font-medium text-muted-foreground">Late</span>
              ) : (
                <span className="text-xs font-medium text-[var(--dot-green)]">On the way</span>
              )}
              <span className="text-xs text-muted-foreground">No real supplier is contacted</span>
            </div>
            <Button type="button" variant="outline" size="sm" disabled={pending} onClick={() => { setError(null); setReceivedBySku(buildInitialReceived(order.lines)); setCounting(true); }}>
              It arrived
            </Button>
          </div>
        ) : order.status === 'received' ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-medium text-[var(--dot-green)]">Arrived and added to stock</span>
            <strong className="text-sm tabular-nums">{totalLabel}</strong>
          </div>
        ) : (
          <span className="text-xs font-medium text-destructive">Rejected. Nothing was sent.</span>
        )}
        {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : null}
      </div>
    </div>
  );
}
