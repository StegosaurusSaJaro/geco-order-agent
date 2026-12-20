'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { askSuggestedQuestionAction, askTeamAction } from './actions';
import { ChatBox } from './ChatBox';
import { ChatThread, type GoalRow } from './ChatThread';
import type { JobRow } from './JobList';
import { SuggestedQuestions } from './SuggestedQuestions';
import type { SupplierOrderView } from './SupplierOrderCard';

export type LocalMessage = { localId: string; text: string; source: 'typed' | 'suggested'; createdAt: string; status: 'sending' | 'sent' | 'failed'; goalId: number | null; error: string | null };

type TeamChatProps = {
  goals: GoalRow[];
  jobsByGoal: Record<number, JobRow[]>;
  ordersByGoal: Record<number, SupplierOrderView[]>;
  hasOlder: boolean;
  olderHref: string;
  agentsPaused: boolean;
  hasWaitingSupplierOrder: boolean;
  hasUnfinishedJobs: boolean;
};

const POLL_INTERVAL_MS = 3000;
const POLL_MAX_MS = 180_000;
const isFreshQuestion = (g: GoalRow, now: number) =>
  g.kind === 'question' && !g.reply && !g.reply_view && Number.isFinite(Date.parse(g.created_at)) && now - Date.parse(g.created_at) < POLL_MAX_MS;
const isWaitingLocal = (m: LocalMessage) => m.status === 'sending' || m.status === 'sent';

export function TeamChat({ goals, jobsByGoal, ordersByGoal, hasOlder, olderHref, agentsPaused, hasWaitingSupplierOrder, hasUnfinishedJobs }: TeamChatProps) {
  const router = useRouter();
  const [localMessages, setLocalMessages] = useState<LocalMessage[]>([]);
  const [scrollSignal, setScrollSignal] = useState(0);
  const nextIdRef = useRef(1);
  const localRef = useRef(localMessages);
  const inFlightRef = useRef(new Set<string>());
  const goalsRef = useRef(goals);
  localRef.current = localMessages;
  goalsRef.current = goals;

  const serverIds = useMemo(() => new Set(goals.map((g) => g.id)), [goals]);
  const visibleLocal = useMemo(() => localMessages.filter((m) => m.goalId === null || !serverIds.has(m.goalId)), [localMessages, serverIds]);
  useEffect(() => setLocalMessages((prev) => { const n = prev.filter((m) => m.goalId === null || !serverIds.has(m.goalId)); return n.length === prev.length ? prev : n; }), [serverIds]);

  const freshGoals = useMemo(() => goals.filter((g) => isFreshQuestion(g, Date.now())), [goals]);
  const disabledQuestions = useMemo(() => new Set([...visibleLocal.filter(isWaitingLocal).map((m) => m.text), ...freshGoals.flatMap((g) => [g.staff_text, g.suggested_question].filter((t): t is string => Boolean(t)))]), [visibleLocal, freshGoals]);
  const disabledRef = useRef(disabledQuestions);
  disabledRef.current = disabledQuestions;
  useEffect(() => {
    if (freshGoals.length === 0) return;
    const timer = setInterval(() => { if (!goalsRef.current.some((g) => isFreshQuestion(g, Date.now()))) return clearInterval(timer); router.refresh(); }, POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [freshGoals.length, router]);

  const dispatch = useCallback((localId: string, text: string, source: 'typed' | 'suggested') => {
    inFlightRef.current.add(localId);
    const finish = (patch: Partial<LocalMessage>) => {
      inFlightRef.current.delete(localId);
      setLocalMessages((prev) => prev.map((m) => (m.localId === localId ? { ...m, ...patch } : m)));
    };
    (source === 'suggested' ? askSuggestedQuestionAction(text) : askTeamAction(text))
      .then((res) => { finish(res.ok ? { status: 'sent', goalId: res.goalId, error: null } : { status: 'failed', error: res.error }); if (res.ok) router.refresh(); })
      .catch(() => finish({ status: 'failed', error: 'Could not send message.' }));
  }, [router]);

  const handleSend = useCallback((rawText: string, source: 'typed' | 'suggested' = 'typed') => {
    const text = rawText.trim();
    if (!text) return;
    if (source === 'suggested' && disabledRef.current.has(text)) return;
    if (source === 'suggested') disabledRef.current.add(text);
    const localId = `local-${nextIdRef.current++}`;
    setLocalMessages((prev) => [...prev, { localId, text, source, createdAt: new Date().toISOString(), status: 'sending', goalId: null, error: null }]);
    setScrollSignal((n) => n + 1);
    dispatch(localId, text, source);
  }, [dispatch]);

  const handleRetry = useCallback((localId: string) => {
    const target = localRef.current.find((m) => m.localId === localId);
    if (!target || target.status !== 'failed' || inFlightRef.current.has(localId)) return;
    setLocalMessages((prev) => prev.map((m) => (m.localId === localId ? { ...m, status: 'sending', error: null } : m)));
    dispatch(localId, target.text, target.source);
  }, [dispatch]);

  return (
    <>
      <ChatThread goals={goals} localMessages={visibleLocal} jobsByGoal={jobsByGoal} ordersByGoal={ordersByGoal} hasOlder={hasOlder} olderHref={olderHref} agentsPaused={agentsPaused} scrollSignal={scrollSignal} hasWaitingMessage={visibleLocal.some(isWaitingLocal) || freshGoals.length > 0} onRetry={handleRetry} onFollowUp={(q) => handleSend(q, 'typed')} />
      <SuggestedQuestions hasWaitingSupplierOrder={hasWaitingSupplierOrder} hasUnfinishedJobs={hasUnfinishedJobs} disabledQuestions={disabledQuestions} onSelect={(q) => handleSend(q, 'suggested')} />
      <ChatBox agentsPaused={agentsPaused} onSend={(text) => handleSend(text, 'typed')} />
    </>
  );
}
