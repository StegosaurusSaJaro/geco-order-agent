'use client';

import { useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { Button } from '@/components/ui/button';
import { useRouterNudge } from '@/lib/useRouterNudge';
import { cn } from '@/lib/utils';
import { setAgentsPausedAction } from './actions';

type PauseSwitchProps = {
  paused: boolean;
  variant?: 'switch' | 'button';
  onSuccess?: (nextPaused: boolean) => void;
};

export function PauseSwitch({ paused, variant = 'switch', onSuccess }: PauseSwitchProps) {
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();
  const router = useRouter();
  const nudgeUntilServerDataArrives = useRouterNudge([paused], pending);

  const handleToggle = () => {
    if (pending) return;
    const nextPaused = !paused;
    startTransition(async () => {
      const result = await setAgentsPausedAction(nextPaused);
      if (result.ok) {
        setError(null);
        onSuccess?.(result.paused);
        router.refresh();
        nudgeUntilServerDataArrives();
      } else {
        setError(result.error);
      }
    });
  };

  return (
    <div className={cn('flex flex-col gap-1 shrink-0', variant === 'switch' ? 'items-end' : 'items-start')}>
      {variant === 'button' ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={pending}
          onClick={handleToggle}
          className="bg-background text-foreground"
        >
          {paused ? 'Resume' : 'Pause all agents'}
        </Button>
      ) : (
        <button
          type="button"
          role="switch"
          aria-checked={!paused}
          aria-label="Agents working"
          disabled={pending}
          onClick={handleToggle}
          className={cn(
            'relative h-6 w-11 shrink-0 cursor-pointer rounded-full border-0 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-50',
            paused ? 'bg-[var(--dot-zinc)]' : 'bg-[var(--dot-green)]',
          )}
        >
          <span
            aria-hidden="true"
            className={cn(
              'absolute top-[3px] size-[18px] rounded-full bg-white transition-all',
              paused ? 'left-[3px]' : 'left-[23px]',
            )}
          />
        </button>
      )}
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
