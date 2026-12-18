'use client';

import { useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { AlertCircle, CheckCircle2 } from 'lucide-react';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';
import {
  deliveryStepAction,
  type DeliveryActionState,
  type DeliveryStep,
} from './actions';

type Props = {
  orderId: string;
  status: string;
};

const STEP_FOR_STATUS: Record<
  string,
  { step: DeliveryStep; label: string; busyLabel: string; heading: string }
> = {
  confirmed: {
    step: 'out_for_delivery',
    label: 'Out for delivery',
    busyLabel: 'Saving…',
    heading: 'Confirmed, not out for delivery yet',
  },
  out_for_delivery: {
    step: 'delivered',
    label: 'Delivered',
    busyLabel: 'Saving…',
    heading: 'Out for delivery, not delivered yet',
  },
};

export function DeliveryActions({ orderId, status }: Props) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const [result, setResult] = useState<DeliveryActionState | null>(null);

  const next = STEP_FOR_STATUS[status];
  if (!next && !result) {
    return null;
  }

  function handleStep(step: DeliveryStep) {
    startTransition(async () => {
      try {
        setResult(await deliveryStepAction(orderId, step));
        router.refresh();
      } catch (err) {
        setResult({
          ok: false,
          message:
            err instanceof Error && err.message
              ? err.message
              : 'Request failed. Please try again.',
        });
      }
    });
  }

  return (
    <div className="flex flex-col gap-3 min-w-0">
      {next ? (
        <section
          aria-label="Delivery"
          className="flex flex-col gap-3 rounded-lg border border-border bg-muted/40 p-4 sm:flex-row sm:items-center sm:justify-between"
        >
          <div className="text-sm font-semibold leading-snug">
            {next.heading}
          </div>
          <Button
            type="button"
            disabled={pending}
            onClick={() => handleStep(next.step)}
            className="sm:flex-none"
          >
            {pending ? next.busyLabel : next.label}
          </Button>
        </section>
      ) : null}

      {result ? (
        <Alert
          role="status"
          variant={result.ok ? 'default' : 'destructive'}
          className={cn(
            result.ok
              ? 'border-emerald-300 bg-emerald-50/90 text-emerald-950 [&>svg]:text-emerald-700'
              : 'border-destructive/40 bg-[var(--destructive-soft)]'
          )}
        >
          {result.ok ? <CheckCircle2 className="size-4" /> : <AlertCircle className="size-4" />}
          <AlertDescription className="text-current">
            <strong className="font-semibold">{result.message}</strong>
          </AlertDescription>
        </Alert>
      ) : null}
    </div>
  );
}
