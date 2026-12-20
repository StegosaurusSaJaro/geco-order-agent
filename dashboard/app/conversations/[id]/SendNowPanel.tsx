'use client';

import { useState, useTransition } from 'react';
import { AlertCircle } from 'lucide-react';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { useRouterNudge } from '@/lib/useRouterNudge';
import { confirmSendNowAction, requestSendNowAction } from './actions';

export type SendNowRequestRow = {
  id: number;
  status: string;
  kind: string | null;
  text: string | null;
  refusal: string | null;
  sent_at: string | null;
};

type SendNowPanelProps = { customerId: string; conversationId: string; request: SendNowRequestRow | null };

function formatSentTime(sentAt: string | null): string | null {
  if (!sentAt) return null;
  const date = new Date(sentAt);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

export function SendNowPanel({ customerId, conversationId, request }: SendNowPanelProps) {
  const [error, setError] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();
  const status = request?.status ?? null;
  const nudgeUntilServerDataArrives = useRouterNudge([request?.id ?? null, status], isPending);

  function runAction(fn: () => Promise<{ error: string | null }>) {
    setError(null);
    startTransition(async () => {
      const result = await fn();
      if (result.error) setError(result.error);
      else nudgeUntilServerDataArrives();
    });
  }

  const sentTime = status === 'sent' ? formatSentTime(request?.sent_at ?? null) : null;

  return (
    <div className="flex flex-col gap-2">
      {error ? (
        <Alert variant="destructive">
          <AlertCircle className="size-4" />
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {status === 'preparing' ? (
        <p className="text-sm text-muted-foreground">Preparing the message…</p>
      ) : status === 'ready' || status === 'confirmed' || status === 'sending' ? (
        <div className="flex flex-col gap-2 rounded-md border bg-muted/40 p-3">
          {request?.text ? <p className="text-sm whitespace-pre-wrap break-words">{request.text}</p> : null}
          <div>
            <Button size="sm" disabled={status !== 'ready' || isPending} onClick={() => request && runAction(() => confirmSendNowAction(request.id, conversationId))}>
              Send
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          {(status === 'refused' || status === 'failed') && request?.refusal ? (
            <Alert variant="destructive">
              <AlertCircle className="size-4" />
              <AlertDescription>{request.refusal}</AlertDescription>
            </Alert>
          ) : null}
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="outline" size="sm" disabled={isPending} onClick={() => runAction(() => requestSendNowAction(customerId, conversationId))}>
              Send follow-up now
            </Button>
            {status === 'sent' ? <span className="text-sm text-muted-foreground">{sentTime ? `Sent ${sentTime}` : 'Sent'}</span> : null}
          </div>
        </div>
      )}
    </div>
  );
}
