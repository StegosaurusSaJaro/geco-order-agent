import { Badge } from '@/components/ui/badge';
import { Card } from '@/components/ui/card';
import { Pagination } from '@/components/Pagination';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { formatDateTime } from '@/lib/format';
import { pageWindow, slicePage } from '@/lib/pagination';
import type { SupplierOrderLineView } from '../team/SupplierOrderCard';

export type PastSupplierOrder = {
  id: number;
  supplier: string | null;
  status: 'received' | 'rejected';
  closedAt: string;
  lines: SupplierOrderLineView[];
};

const PAGE_SIZE = 10;
const formatQty = (value: number) => String(Math.round(value * 100) / 100);

function isOrderShort(order: PastSupplierOrder): boolean {
  if (order.status !== 'received') return false;
  return order.lines.some((l) => (l.receivedQty ?? 0) < (l.approvedPacks ?? l.draftedPacks) * l.packSize);
}

function isNothingArrived(order: PastSupplierOrder): boolean {
  return order.status === 'received' && order.lines.length > 0 && order.lines.every((l) => (l.receivedQty ?? 0) <= 0);
}

function formatItemsSummary(order: PastSupplierOrder): string {
  if (order.status === 'rejected') return 'Nothing sent';
  if (order.lines.length === 0) return '—';
  return order.lines
    .map((line) => {
      const ordered = (line.approvedPacks ?? line.draftedPacks) * line.packSize;
      const received = line.receivedQty ?? 0;
      return received < ordered
        ? `${line.name}: ${formatQty(received)} / ${formatQty(ordered)}`
        : `${line.name}: ${formatQty(received)}`;
    })
    .join(', ');
}

function ResultBadge({ order }: { order: PastSupplierOrder }) {
  if (order.status === 'rejected') {
    return <Badge variant="secondary" className="font-medium text-muted-foreground">Rejected</Badge>;
  }
  if (isNothingArrived(order)) {
    return (
      <Badge variant="outline" className="border-amber-500/40 bg-amber-500/10 font-medium text-amber-700 dark:text-amber-400">
        Nothing arrived
      </Badge>
    );
  }
  if (isOrderShort(order)) {
    return (
      <Badge variant="outline" className="border-amber-500/40 bg-amber-500/10 font-medium text-amber-700 dark:text-amber-400">
        Arrived short
      </Badge>
    );
  }
  return (
    <Badge variant="outline" className="border-emerald-500/40 bg-emerald-500/10 font-medium text-emerald-700 dark:text-emerald-400">
      Arrived
    </Badge>
  );
}

export function PastOrders({ orders, requestedPage }: { orders: PastSupplierOrder[]; requestedPage: number }) {
  if (orders.length === 0) {
    return <Card className="px-4 py-8 text-center text-sm text-muted-foreground">No past orders yet.</Card>;
  }
  const pages = pageWindow(requestedPage, orders.length, PAGE_SIZE);
  const visible = slicePage(orders, pages);

  return (
    <Card className="gap-0 overflow-hidden py-0">
      <div className="hidden md:block">
        <Table>
          <TableHeader className="bg-sidebar">
            <TableRow className="hover:bg-transparent">
              <TableHead className="px-4 text-xs font-medium text-muted-foreground">Order</TableHead>
              <TableHead className="px-4 text-xs font-medium text-muted-foreground">Supplier</TableHead>
              <TableHead className="px-4 text-xs font-medium text-muted-foreground">Closed</TableHead>
              <TableHead className="px-4 text-xs font-medium text-muted-foreground">Items</TableHead>
              <TableHead className="px-4 text-xs font-medium text-muted-foreground">Result</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {visible.map((order) => (
              <TableRow key={order.id} className="hover:bg-sidebar/70">
                <TableCell className="px-4 py-3 font-medium tabular-nums">#{order.id}</TableCell>
                <TableCell className="px-4 py-3 text-muted-foreground">{order.supplier ?? '—'}</TableCell>
                <TableCell className="px-4 py-3 text-muted-foreground tabular-nums">{formatDateTime(order.closedAt)}</TableCell>
                <TableCell className="max-w-md whitespace-normal px-4 py-3 text-sm text-foreground">{formatItemsSummary(order)}</TableCell>
                <TableCell className="px-4 py-3"><ResultBadge order={order} /></TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <div className="divide-y divide-border md:hidden">
        {visible.map((order) => (
          <div key={order.id} className="space-y-1.5 px-4 py-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-baseline gap-2">
                <span className="text-sm font-medium tabular-nums">#{order.id}</span>
                {order.supplier ? <span className="text-xs text-muted-foreground">{order.supplier}</span> : null}
              </div>
              <ResultBadge order={order} />
            </div>
            <p className="text-xs text-muted-foreground tabular-nums">{formatDateTime(order.closedAt)}</p>
            <p className="text-sm text-foreground">{formatItemsSummary(order)}</p>
          </div>
        ))}
      </div>
      <Pagination basePath="/supplier-orders" itemLabel="orders" pages={pages} />
    </Card>
  );
}
