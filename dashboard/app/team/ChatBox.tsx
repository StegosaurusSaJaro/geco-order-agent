'use client';

import { useState, useTransition, type FormEvent, type KeyboardEvent } from 'react';
import { useRouter } from 'next/navigation';
import { ArrowUp } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { PauseSwitch } from '../activity/PauseSwitch';
import { askTeamAction } from './actions';

type ChatBoxProps = {
  agentsPaused: boolean;
};

export function ChatBox({ agentsPaused }: ChatBoxProps) {
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [pausePromptOpen, setPausePromptOpen] = useState(false);
  const [pending, startTransition] = useTransition();
  const router = useRouter();

  const sendQuestion = () => {
    if (pending || !text.trim()) return;
    startTransition(async () => {
      const result = await askTeamAction(text);
      if (result.ok) {
        setText('');
        setError(null);
        setPausePromptOpen(false);
        router.refresh();
      } else {
        setError(result.error);
      }
    });
  };

  const submit = () => {
    if (pending || !text.trim()) return;
    if (!agentsPaused && /\bpause\b/i.test(text)) {
      setPausePromptOpen(true);
      setError(null);
      return;
    }
    sendQuestion();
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
          onChange={(e) => {
            const next = e.target.value;
            setText(next);
            if (pausePromptOpen && !/\bpause\b/i.test(next)) {
              setPausePromptOpen(false);
            }
          }}
          onKeyDown={handleKeyDown}
          disabled={pending}
          className="min-w-0 flex-1 resize-none bg-transparent py-1 text-base md:text-sm outline-none placeholder:text-muted-foreground"
        />
        <Button type="submit" size="icon" aria-label="Send" disabled={pending || !text.trim()} className="shrink-0">
          <ArrowUp className="size-4" />
        </Button>
      </div>
      {pausePromptOpen && !agentsPaused && (
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-sidebar/60 px-3 py-2 text-xs text-foreground">
          <span>I can pause every agent. Nothing new will start, and Buyers can still order.</span>
          <div className="flex flex-wrap items-center gap-3">
            <PauseSwitch
              paused={false}
              variant="button"
              onSuccess={() => {
                setPausePromptOpen(false);
                setText('');
              }}
            />
            <button
              type="button"
              disabled={pending}
              onClick={sendQuestion}
              className="text-xs font-medium text-foreground underline underline-offset-3 hover:text-muted-foreground disabled:opacity-50"
            >
              Send as a question
            </button>
          </div>
        </div>
      )}
      {error && <p role="alert" className="mt-1.5 text-xs text-destructive">{error}</p>}
    </form>
  );
}
