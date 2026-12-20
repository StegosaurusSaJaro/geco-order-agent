'use client';

import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { ArrowUp } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { PauseSwitch } from '../activity/PauseSwitch';

type ChatBoxProps = {
  agentsPaused: boolean;
  onSend: (text: string) => void;
};

const MAX_LINES = 5;

export function ChatBox({ agentsPaused, onSend }: ChatBoxProps) {
  const [text, setText] = useState('');
  const [pausePromptOpen, setPausePromptOpen] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const lineHeight = parseFloat(getComputedStyle(el).lineHeight) || 20;
    const maxHeight = lineHeight * MAX_LINES + 8;
    el.style.height = `${Math.min(el.scrollHeight, maxHeight)}px`;
    el.style.overflowY = el.scrollHeight > maxHeight ? 'auto' : 'hidden';
  }, [text]);

  const sendQuestion = () => {
    if (!text.trim()) return;
    const value = text;
    setText('');
    setPausePromptOpen(false);
    onSend(value);
    textareaRef.current?.focus();
  };

  const submit = () => {
    if (!text.trim()) return;
    if (!agentsPaused && /\bpause\b/i.test(text)) {
      setPausePromptOpen(true);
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
      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      submit();
    }
  };

  return (
    <form onSubmit={handleSubmit} className="border-t border-border bg-card p-3">
      <div className="flex items-end gap-2 rounded-xl border border-input bg-background px-3 py-1.5">
        <textarea
          ref={textareaRef}
          rows={1}
          aria-label="Message the Operations Assistant"
          placeholder="Ask the Operations Assistant a question"
          value={text}
          onChange={(e) => {
            const next = e.target.value;
            setText(next);
            if (pausePromptOpen && !/\bpause\b/i.test(next)) {
              setPausePromptOpen(false);
            }
          }}
          onKeyDown={handleKeyDown}
          className="min-w-0 flex-1 resize-none bg-transparent py-1 text-base md:text-sm outline-none placeholder:text-muted-foreground"
        />
        <Button type="submit" size="icon" aria-label="Send" disabled={!text.trim()} className="shrink-0">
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
              onClick={sendQuestion}
              className="min-h-9 text-xs font-medium text-foreground underline underline-offset-3 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50 hover:text-muted-foreground"
            >
              Send as a question
            </button>
          </div>
        </div>
      )}
    </form>
  );
}
