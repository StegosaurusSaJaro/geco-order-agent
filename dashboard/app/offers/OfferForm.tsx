'use client';

import { useState, useTransition } from 'react';
import { Check, X } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { formatCurrency } from '@/lib/format';
import { useRouterNudge } from '@/lib/useRouterNudge';
import { saveOfferAction, type SaveOfferResult } from './actions';

export type ProductOption = {
  sku: string;
  name: string;
  cost: number | null;
};

export type TierOption = {
  id: number;
  name: string;
};

export type TierPrice = {
  tierId: number;
  sku: string;
  unitPrice: number;
};

const CENTS_PER_UNIT = 100;
const PERCENT_PER_WHOLE = 100;
const HUNDREDTHS_PER_PERCENT = 100;
const WHOLE_IN_HUNDREDTHS = PERCENT_PER_WHOLE * HUNDREDTHS_PER_PERCENT;
const FLOOR_PERCENT_OF_COST = 105;
const PERCENT_PATTERN = /^(\d+(\.\d{0,2})?|\.\d{1,2})$/;

const SELECT_CLASS_NAME =
  'h-9 w-full min-w-0 rounded-md border border-input bg-background px-3 py-1 text-base shadow-xs transition-[color,box-shadow] outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm dark:bg-input/30';

function toCents(amount: number): number {
  return Math.round(amount * CENTS_PER_UNIT);
}

export function parsePercent(text: string): number | null {
  const trimmed = text.trim();
  if (!PERCENT_PATTERN.test(trimmed)) return null;
  const hundredths = Math.round(Number(trimmed) * HUNDREDTHS_PER_PERCENT);
  return hundredths > 0 && hundredths < WHOLE_IN_HUNDREDTHS ? hundredths : null;
}

export function floorCents(cost: number): number {
  return Math.ceil((toCents(cost) * FLOOR_PERCENT_OF_COST) / PERCENT_PER_WHOLE);
}

export function offerPriceCents(unitPrice: number, percentHundredths: number): number {
  const scaled = toCents(unitPrice) * (WHOLE_IN_HUNDREDTHS - percentHundredths);
  return Math.floor((scaled + WHOLE_IN_HUNDREDTHS / 2) / WHOLE_IN_HUNDREDTHS);
}

export function checkOffer({
  cost,
  percentText,
  tiers,
  prices,
}: {
  cost: number | null;
  percentText: string;
  tiers: TierOption[];
  prices: TierPrice[];
}) {
  const percent = parsePercent(percentText);
  const floor = cost === null ? null : floorCents(cost);
  const rows = tiers.map((tier) => {
    const unitPrice = prices.find((price) => price.tierId === tier.id)?.unitPrice ?? null;
    const offer =
      unitPrice === null || percent === null ? null : offerPriceCents(unitPrice, percent);
    const tooLow = offer !== null && floor !== null && offer < floor;
    return { tier, unitPrice, offer, tooLow };
  });
  const allowed =
    percent !== null &&
    floor !== null &&
    rows.length > 0 &&
    rows.every((row) => row.offer !== null && !row.tooLow);

  return { percent, floor, rows, allowed };
}

function formatCents(cents: number): string {
  return formatCurrency(cents / CENTS_PER_UNIT);
}

export function OfferForm({
  products,
  tiers,
  prices,
}: {
  products: ProductOption[];
  tiers: TierOption[];
  prices: TierPrice[];
}) {
  const [sku, setSku] = useState(products[0]?.sku ?? '');
  const [percentText, setPercentText] = useState('');
  const [startsOn, setStartsOn] = useState('');
  const [endsOn, setEndsOn] = useState('');
  const [pending, startTransition] = useTransition();
  const nudgeUntilServerDataArrives = useRouterNudge([], pending);
  const [result, setResult] = useState<SaveOfferResult | null>(null);

  const cost = products.find((product) => product.sku === sku)?.cost ?? null;
  const check = checkOffer({
    cost,
    percentText,
    tiers,
    prices: prices.filter((price) => price.sku === sku),
  });
  const datesOutOfOrder = startsOn !== '' && endsOn !== '' && endsOn < startsOn;
  const canSave = check.allowed && startsOn !== '' && endsOn !== '' && !datesOutOfOrder;

  function problem(): string | null {
    if (cost === null) return 'This product has no cost, so no Offer can be saved on it.';
    if (check.rows.some((row) => row.unitPrice === null)) {
      return 'Every tier needs a price for this product before an Offer can be saved.';
    }
    if (percentText !== '' && check.percent === null) {
      return 'Enter a discount above 0 and below 100, with up to 2 decimals.';
    }
    if (check.rows.some((row) => row.tooLow)) {
      return 'This Offer cannot be saved. Every tier must stay above cost plus 5%.';
    }
    if (datesOutOfOrder) return 'The end date is before the start date.';
    return null;
  }

  const message = problem();

  function edit(setValue: (value: string) => void) {
    return (event: { target: { value: string } }) => {
      setValue(event.target.value);
      setResult(null);
    };
  }

  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSave) return;

    setResult(null);
    startTransition(async () => {
      try {
        const next = await saveOfferAction({ sku, discountPct: percentText, startsOn, endsOn });
        setResult(next);
        nudgeUntilServerDataArrives();
        if (next.status === 'saved') {
          setPercentText('');
          setStartsOn('');
          setEndsOn('');
        }
      } catch (err) {
        setResult({
          status: 'error',
          message:
            err instanceof Error && err.message
              ? err.message
              : 'Request failed. Please try again.',
        });
      }
    });
  }

  return (
    <form onSubmit={handleSubmit} className="grid items-start gap-5 lg:grid-cols-2">
      <Card className="py-0 gap-0 overflow-hidden">
        <CardHeader className="flex flex-row items-center border-b border-border px-4 py-3">
          <CardTitle className="text-[13.5px] font-semibold">New Offer</CardTitle>
        </CardHeader>
        <div className="flex flex-col gap-3 px-4 py-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="offer-product">Product</Label>
            <select
              id="offer-product"
              value={sku}
              onChange={edit(setSku)}
              disabled={pending}
              className={SELECT_CLASS_NAME}
            >
              {products.map((product) => (
                <option key={product.sku} value={product.sku}>
                  {product.name}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="offer-discount">Discount (%)</Label>
            <Input
              id="offer-discount"
              type="text"
              inputMode="decimal"
              value={percentText}
              onChange={edit(setPercentText)}
              disabled={pending}
            />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="offer-starts">Starts</Label>
              <Input
                id="offer-starts"
                type="date"
                value={startsOn}
                onChange={edit(setStartsOn)}
                disabled={pending}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="offer-ends">Ends</Label>
              <Input
                id="offer-ends"
                type="date"
                value={endsOn}
                min={startsOn}
                onChange={edit(setEndsOn)}
                disabled={pending}
              />
            </div>
          </div>
        </div>
      </Card>

      <Card className="py-0 gap-0 overflow-hidden">
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
          <CardTitle className="text-[13.5px] font-semibold">Price for each tier</CardTitle>
          {check.floor !== null ? (
            <span className="text-xs text-muted-foreground tabular-nums">
              Cost {formatCurrency(cost ?? 0)} · Lowest allowed {formatCents(check.floor)}
            </span>
          ) : null}
        </CardHeader>
        <Table>
          <TableHeader className="bg-sidebar">
            <TableRow className="hover:bg-transparent">
              <TableHead className="px-4 text-xs font-medium text-muted-foreground">Tier</TableHead>
              <TableHead className="px-2 text-right text-xs font-medium text-muted-foreground">
                Now
              </TableHead>
              <TableHead className="px-2 text-right text-xs font-medium text-muted-foreground">
                With Offer
              </TableHead>
              <TableHead className="px-4 text-xs font-medium text-muted-foreground">Check</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {check.rows.map((row) => (
              <TableRow key={row.tier.id}>
                <TableCell className="px-4 py-3 whitespace-normal">{row.tier.name}</TableCell>
                <TableCell className="px-2 py-3 text-right tabular-nums">
                  {row.unitPrice === null ? 'No price' : formatCurrency(row.unitPrice)}
                </TableCell>
                <TableCell className="px-2 py-3 text-right font-medium tabular-nums">
                  {row.offer === null ? '-' : formatCents(row.offer)}
                </TableCell>
                <TableCell className="px-4 py-3">
                  {row.tooLow ? (
                    <span className="inline-flex items-center gap-1 font-medium text-destructive">
                      <X aria-hidden="true" className="size-3.5" />
                      Too low
                    </span>
                  ) : row.offer !== null && check.floor !== null ? (
                    <span className="inline-flex items-center gap-1 font-medium text-emerald-700">
                      <Check aria-hidden="true" className="size-3.5" />
                      Allowed
                    </span>
                  ) : (
                    <span className="text-muted-foreground">-</span>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border px-4 py-3">
          <div role="status" className="min-w-0 flex-1 basis-48 text-sm">
            {result ? (
              <span className={result.status === 'saved' ? 'text-emerald-700' : 'text-destructive'}>
                {result.message}
              </span>
            ) : message ? (
              <span className="text-destructive">{message}</span>
            ) : (
              <span className="text-muted-foreground">
                {canSave
                  ? 'Every tier stays above cost plus 5%.'
                  : 'Enter a discount and dates to save.'}
              </span>
            )}
          </div>
          <Button type="submit" size="sm" disabled={pending || !canSave}>
            {pending ? 'Saving…' : 'Save Offer'}
          </Button>
        </div>
      </Card>
    </form>
  );
}
