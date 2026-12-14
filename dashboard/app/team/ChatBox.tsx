'use client';

import { useState, useTransition, type FormEvent, type KeyboardEvent } from 'react';
import { useRouter } from 'next/navigation';
import { ArrowUp } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { askTeamAction } from './actions';

export function ChatBox() {
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();
  const router = useRouter();

  const submit = () => {
    if (pending || !text.trim()) return;
    startTransition(async () => {
      const result = await askTeamAction(text);
      if (result.ok) {
        setText('');
        setError(null);
        router.refresh();
      } else {
        setError(result.error);
      }
    });
  };

  const handleSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    submit();
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  };

  return (
    <form onSubmit={handleSubmit} className="border-t border-border bg-card p-3">
      <div className="flex items-end gap-2 rounded-xl border border-input bg-background px-3 py-1.5">
        <textarea
          rows={1}
          aria-label="Message the Orchestrator"
          placeholder="Ask the Orchestrator a question"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={handleKeyDown}
          disabled={pending}
          className="min-w-0 flex-1 resize-none bg-transparent py-1 text-base md:text-sm outline-none placeholder:text-muted-foreground"
        />
        <Button type="submit" size="icon" aria-label="Send" disabled={pending || !text.trim()} className="shrink-0">
          <ArrowUp className="size-4" />
        </Button>
      </div>
      {error && <p role="alert" className="mt-1.5 text-xs text-destructive">{error}</p>}
    </form>
  );
}
