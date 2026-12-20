'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import {
  ACTION_LABELS,
  RecentChanges,
  actorLabel,
  type Change,
  type ChangeAction,
} from '@/app/questions/RecentChanges';
import {
  confirmAnswerAction,
  undoSaveAction,
  type ConfirmTarget,
  type QuestionActionResult,
  type UndoTarget,
} from '@/app/questions/actions';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { Pagination } from '@/components/Pagination';
import { formatDateTime } from '@/lib/format';
import { LIST_PAGE_SIZE } from '@/lib/list-page-size';
import { pageWindow, slicePage } from '@/lib/pagination';
import { useRouterNudge } from '@/lib/useRouterNudge';
import { cn } from '@/lib/utils';
import { KnowledgeGraph } from './KnowledgeGraph';
import { settleAnswersAction, type SettleMode } from './actions';
import { TOPICS, TOPIC_LABELS, type KnowledgeTopic, type ProductFactKey } from './topics';

const KNOWLEDGE_PATH = '/knowledge';
const VIEW_STORAGE_KEY = 'kbView';
const PANEL_SCROLL_MAX_WIDTH = '(max-width: 899px)';
const PANEL_SCROLLS_AFTER_CONFIRM_NEXT = 2;
const FOOD_SAFETY_NOTE = 'Food safety: check it against the latest supplier spec sheet before you confirm.';
const REQUEST_FAILED_MESSAGE = 'Request failed. Please try again.';

export type KnowledgeHistoryItem = {
  id: number;
  entry_id: number;
  action: ChangeAction;
  actor: string;
  at: string;
};

export type KnowledgeEntryItem = {
  id: number;
  title: string;
  topic: KnowledgeTopic;
  answer: string;
  wordings: string | null;
  source: string | null;
  status: 'unconfirmed' | 'approved';
  check_again_on: string | null;
  created_at: string;
};

export type KnowledgeLink = {
  from_id: number;
  to_id: number;
  kind: 'conflicts_with' | 'related_to';
};

export type KnowledgeFactItem = {
  sku: string;
  fact: ProductFactKey;
  value: 'yes' | 'no';
  title: string;
  confirmed: boolean;
};

type ListItem =
  | { key: string; kind: 'entry'; entry: KnowledgeEntryItem }
  | { key: string; kind: 'fact'; fact: KnowledgeFactItem };

type ListGroup = { label: string; items: ListItem[] };

type ListMode = 'waiting' | 'all';

type Notice = { tone: 'ok' | 'error'; text: string };

export type KnowledgeViewProps = {
  entries: KnowledgeEntryItem[];
  facts: KnowledgeFactItem[];
  links: KnowledgeLink[];
  historyByEntry: Record<number, KnowledgeHistoryItem[]>;
  recentChanges: Change[];
  lastChangeAt: string | null;
  requestedPage: number;
};

const entryKey = (id: number) => `entry-${id}`;

const factKey = (fact: KnowledgeFactItem) => `fact-${fact.sku}-${fact.fact}`;

const isWaiting = (item: ListItem) => (item.kind === 'fact' ? !item.fact.confirmed : item.entry.status === 'unconfirmed');

const isFoodSafety = (item: ListItem) => item.kind === 'fact' || item.entry.topic === 'food_safety';

function itemTitle(item: ListItem) {
  return item.kind === 'entry' ? item.entry.title : item.fact.title;
}

function confirmTargetOf(item: ListItem): ConfirmTarget {
  return item.kind === 'entry'
    ? { kind: 'entry', entryId: item.entry.id }
    : { kind: 'fact', sku: item.fact.sku, fact: item.fact.fact, value: item.fact.value };
}

function undoTargetOf(item: ListItem): UndoTarget {
  return item.kind === 'entry'
    ? { kind: 'entry', entryId: item.entry.id }
    : { kind: 'fact', sku: item.fact.sku, fact: item.fact.fact };
}

function formatCheckAgainDate(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat('en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: 'Asia/Manila',
  }).format(date);
}

export function KnowledgeView({
  entries,
  facts,
  links,
  historyByEntry,
  recentChanges,
  lastChangeAt,
  requestedPage,
}: KnowledgeViewProps) {
  const orderedEntries = useMemo(() => {
    const rank = new Map<KnowledgeTopic, number>(TOPICS.map((t, i) => [t, i]));
    return [...entries].sort((a, b) => (rank.get(a.topic) ?? 99) - (rank.get(b.topic) ?? 99));
  }, [entries]);

  const entryById = useMemo(
    () => new Map<number, KnowledgeEntryItem>(orderedEntries.map((e) => [e.id, e])),
    [orderedEntries]
  );

  const { conflictsByEntry, relatedByEntry, conflictPairCount, linkCount } = useMemo(() => {
    const conflicts = new Map<number, number[]>();
    const related = new Map<number, number[]>();
    const seen = new Set<string>();
    let conflictPairs = 0;
    let totalLinks = 0;
    const add = (map: Map<number, number[]>, id: number, other: number) => {
      const cur = map.get(id) ?? [];
      if (!cur.includes(other)) map.set(id, [...cur, other]);
    };
    for (const link of links) {
      if (!entryById.has(link.from_id) || !entryById.has(link.to_id)) continue;
      const key = `${link.kind}:${Math.min(link.from_id, link.to_id)}:${Math.max(link.from_id, link.to_id)}`;
      if (link.kind === 'conflicts_with') {
        add(conflicts, link.from_id, link.to_id);
        add(conflicts, link.to_id, link.from_id);
        if (!seen.has(key)) {
          seen.add(key);
          conflictPairs += 1;
          totalLinks += 1;
        }
      } else {
        add(related, link.from_id, link.to_id);
        add(related, link.to_id, link.from_id);
        if (!seen.has(key)) {
          seen.add(key);
          totalLinks += 1;
        }
      }
    }
    return { conflictsByEntry: conflicts, relatedByEntry: related, conflictPairCount: conflictPairs, linkCount: totalLinks };
  }, [links, entryById]);

  const [view, setView] = useState<'map' | 'graph'>('map');
  const [selectedTopic, setSelectedTopic] = useState<KnowledgeTopic | null>(null);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [listMode, setListMode] = useState<ListMode>(
    facts.filter((f) => !f.confirmed).length + entries.filter((e) => e.status === 'unconfirmed').length > 0 ? 'waiting' : 'all'
  );
  const [notice, setNotice] = useState<Notice | null>(null);
  const [pending, setPending] = useState(false);
  const router = useRouter();
  const panelRef = useRef<HTMLDivElement | null>(null);
  const panelScrollsLeft = useRef(0);
  const [panelScrollTick, setPanelScrollTick] = useState(0);
  const followKey = useRef<string | null>(null);
  const shownPage = useRef(requestedPage);
  const nudgeUntilServerDataArrives = useRouterNudge([entries, facts]);

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(VIEW_STORAGE_KEY);
      if (saved === 'map' || saved === 'graph') setView(saved);
    } catch {}
  }, []);

  const handleSetView = (next: 'map' | 'graph') => {
    setView(next);
    try {
      window.localStorage.setItem(VIEW_STORAGE_KEY, next);
    } catch {}
  };

  const confirmedCount = orderedEntries.filter((e) => e.status === 'approved').length;
  const waitingCount = orderedEntries.length - confirmedCount + facts.filter((f) => !f.confirmed).length;

  const entriesByTopic = useMemo(() => {
    const grouped = new Map<KnowledgeTopic, KnowledgeEntryItem[]>(TOPICS.map((t) => [t, []]));
    for (const entry of orderedEntries) grouped.get(entry.topic)?.push(entry);
    return grouped;
  }, [orderedEntries]);

  const itemByKey = useMemo(() => {
    const map = new Map<string, ListItem>();
    for (const entry of orderedEntries) map.set(entryKey(entry.id), { key: entryKey(entry.id), kind: 'entry', entry });
    for (const fact of facts) map.set(factKey(fact), { key: factKey(fact), kind: 'fact', fact });
    return map;
  }, [orderedEntries, facts]);

  const groups = useMemo<ListGroup[]>(() => {
    const entryItems = (list: KnowledgeEntryItem[]): ListItem[] =>
      list.map((entry) => ({ key: entryKey(entry.id), kind: 'entry', entry }));
    const toFactItems = (list: KnowledgeFactItem[]): ListItem[] => list.map((fact) => ({ key: factKey(fact), kind: 'fact', fact }));
    const waitingFirst = (list: KnowledgeEntryItem[]) => [
      ...list.filter((e) => e.status === 'unconfirmed'),
      ...list.filter((e) => e.status === 'approved'),
    ];
    let result: ListGroup[];
    if (selectedTopic) {
      const inTopic = entriesByTopic.get(selectedTopic) ?? [];
      result = [{ label: TOPIC_LABELS[selectedTopic], items: entryItems(listMode === 'waiting' ? waitingFirst(inTopic) : inTopic) }];
    } else if (listMode === 'waiting') {
      result = [
        { label: 'Waiting for you', items: entryItems(orderedEntries.filter((e) => e.status === 'unconfirmed')) },
        { label: 'Product facts', items: toFactItems(facts.filter((f) => !f.confirmed)) },
        {
          label: 'Confirmed',
          items: [...entryItems(orderedEntries.filter((e) => e.status === 'approved')), ...toFactItems(facts.filter((f) => f.confirmed))],
        },
      ];
    } else {
      result = [
        ...TOPICS.map((topic) => ({ label: TOPIC_LABELS[topic], items: entryItems(entriesByTopic.get(topic) ?? []) })),
        { label: 'Product facts', items: toFactItems(facts) },
      ];
    }
    return result.filter((group) => group.items.length > 0);
  }, [orderedEntries, entriesByTopic, facts, selectedTopic, listMode]);

  const flatItems = useMemo(() => groups.flatMap((group) => group.items), [groups]);
  const pages = pageWindow(requestedPage, flatItems.length, LIST_PAGE_SIZE);
  shownPage.current = pages.page;
  const visibleGroups = useMemo(() => {
    const visibleKeys = new Set(slicePage(flatItems, pages).map((item) => item.key));
    return groups
      .map((group) => ({ ...group, items: group.items.filter((item) => visibleKeys.has(item.key)) }))
      .filter((group) => group.items.length > 0);
  }, [groups, flatItems, pages]);
  const selectedItem = (selectedKey ? itemByKey.get(selectedKey) : undefined) ?? flatItems[0] ?? null;
  const selectedEntry = selectedItem?.kind === 'entry' ? selectedItem.entry : null;
  const selectedFact = selectedItem?.kind === 'fact' ? selectedItem.fact : null;
  const activeSelectedId = selectedEntry?.id ?? null;
  const selectedWaiting = selectedItem ? isWaiting(selectedItem) : false;
  const listTitle = selectedTopic ? TOPIC_LABELS[selectedTopic] : listMode === 'waiting' ? 'Waiting first' : 'All answers';

  const showPage = (page: number) => {
    router.replace(page > 1 ? `${KNOWLEDGE_PATH}?page=${page}` : KNOWLEDGE_PATH, { scroll: false });
  };

  const changeFilter = () => {
    followKey.current = null;
    if (shownPage.current > 1) showPage(1);
  };

  useEffect(() => {
    const key = followKey.current;
    if (!key) return;
    const index = flatItems.findIndex((item) => item.key === key);
    if (index < 0) return;
    const targetPage = Math.floor(index / LIST_PAGE_SIZE) + 1;
    if (targetPage !== shownPage.current) {
      router.replace(targetPage > 1 ? `${KNOWLEDGE_PATH}?page=${targetPage}` : KNOWLEDGE_PATH, { scroll: false });
    }
  }, [flatItems, requestedPage, router]);

  const requestPanelScroll = (times: number) => {
    if (!window.matchMedia(PANEL_SCROLL_MAX_WIDTH).matches) return;
    panelScrollsLeft.current = times;
    setPanelScrollTick((tick) => tick + 1);
  };

  useEffect(() => {
    if (panelScrollsLeft.current <= 0) return;
    panelScrollsLeft.current -= 1;
    panelRef.current?.scrollIntoView({ block: 'start' });
  }, [panelScrollTick, selectedItem?.key, entries, facts]);

  const chooseItem = (key: string) => {
    followKey.current = null;
    setSelectedKey(key);
    setNotice(null);
    requestPanelScroll(1);
  };

  const selectEntry = (id: number) => {
    setSelectedKey(entryKey(id));
    setSelectedTopic(null);
    setNotice(null);
  };

  const nextWaitingKey = (currentKey: string): string | null => {
    const index = flatItems.findIndex((item) => item.key === currentKey);
    const others = index < 0 ? flatItems : [...flatItems.slice(index + 1), ...flatItems.slice(0, index)];
    return others.find((item) => item !== undefined && isWaiting(item) && item.key !== currentKey)?.key ?? null;
  };

  const runAction = async (run: () => Promise<QuestionActionResult>, successText: string, moveToKey: string | null) => {
    setNotice(null);
    setPending(true);
    try {
      const result = await run();
      if (result.outcome === 'ok' || result.outcome === 'handled' || result.outcome === 'stale') {
        setNotice({ tone: 'ok', text: result.outcome === 'ok' ? successText : result.message });
        if (moveToKey && result.outcome !== 'stale') {
          followKey.current = moveToKey;
          setSelectedKey(moveToKey);
          const moveIndex = flatItems.findIndex((item) => item.key === moveToKey);
          if (moveIndex >= 0) showPage(Math.floor(moveIndex / LIST_PAGE_SIZE) + 1);
          requestPanelScroll(PANEL_SCROLLS_AFTER_CONFIRM_NEXT);
        }
        router.refresh();
        nudgeUntilServerDataArrives();
      } else {
        setNotice({ tone: 'error', text: result.message });
      }
    } catch (err) {
      setNotice({ tone: 'error', text: err instanceof Error && err.message ? err.message : REQUEST_FAILED_MESSAGE });
    } finally {
      setPending(false);
    }
  };

  const confirmSelected = (andNext: boolean) => {
    if (!selectedItem) return;
    runAction(
      () => confirmAnswerAction(confirmTargetOf(selectedItem)),
      `Confirmed: ${itemTitle(selectedItem)}`,
      andNext ? nextWaitingKey(selectedItem.key) : null
    );
  };

  const undoSelected = () => {
    if (!selectedItem) return;
    runAction(
      () => undoSaveAction(undoTargetOf(selectedItem)),
      selectedWaiting ? `Stopped using: ${itemTitle(selectedItem)}` : `Undid: ${itemTitle(selectedItem)}`,
      null
    );
  };

  const toEntries = (ids: number[]) =>
    ids.map((id) => entryById.get(id)).filter((item): item is KnowledgeEntryItem => Boolean(item));
  const selectedConflicts = selectedEntry ? toEntries(conflictsByEntry.get(selectedEntry.id) ?? []) : [];
  const selectedRelated = selectedEntry ? toEntries(relatedByEntry.get(selectedEntry.id) ?? []) : [];
  const settleConfirmsSelected = selectedWaiting && selectedConflicts.length === 1;
  const confirmBlockedByConflict = selectedWaiting && selectedConflicts.length > 0;

  const settleSelected = (other: KnowledgeEntryItem, mode: SettleMode) => {
    if (!selectedEntry) return;
    const confirmedNow = settleConfirmsSelected;
    runAction(
      () =>
        settleAnswersAction({
          keepId: selectedEntry.id,
          otherId: other.id,
          mode,
          keepStatus: selectedEntry.status,
          otherStatus: other.status,
          keepAnswer: selectedEntry.answer,
          otherAnswer: other.answer,
          confirmedNow,
        }),
      confirmedNow
        ? mode === 'keep'
          ? `Kept and confirmed: ${selectedEntry.title}. Buyers now get this answer.`
          : `Marked still correct and confirmed: ${selectedEntry.title}. Buyers now get this answer.`
        : mode === 'keep'
          ? `Kept: ${selectedEntry.title}`
          : `Marked still correct: ${selectedEntry.title}`,
      null
    );
  };
  const selectedWordings = selectedEntry?.wordings
    ? selectedEntry.wordings.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
    : [];
  const selectedHistory = selectedEntry ? (historyByEntry[selectedEntry.id] ?? []) : [];

  return (
    <>
      <div className="flex flex-wrap gap-x-4.5 gap-y-1.5 text-[13px] text-muted-foreground">
        <span><b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{confirmedCount}</b> confirmed</span>
        <span><b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{waitingCount}</b> waiting for you</span>
        <span><b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{conflictPairCount}</b> {conflictPairCount === 1 ? 'conflict' : 'conflicts'}</span>
        <span><b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{linkCount}</b> {linkCount === 1 ? 'link' : 'links'}</span>
        <span>Last change <b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{formatDateTime(lastChangeAt)}</b></span>
      </div>

      <div className="flex items-center gap-3 flex-wrap">
        <div className="hidden min-[900px]:inline-flex rounded-lg bg-sidebar p-[3px]" role="tablist" aria-label="View">
          {(['map', 'graph'] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              role="tab"
              aria-selected={view === tab}
              onClick={() => handleSetView(tab)}
              className={cn(
                'h-[30px] rounded-md px-3.5 text-sm font-medium transition-colors cursor-pointer',
                view === tab ? 'bg-card text-foreground shadow-xs' : 'text-muted-foreground hover:text-foreground'
              )}
            >
              {tab === 'map' ? 'Topic map' : 'Graph'}
            </button>
          ))}
        </div>
        <div className="inline-flex gap-2" role="group" aria-label="List order">
          {([
            { mode: 'waiting', label: 'Waiting first' },
            { mode: 'all', label: 'All answers' },
          ] as const).map((option) => (
            <button
              key={option.mode}
              type="button"
              aria-pressed={listMode === option.mode}
              onClick={() => {
                changeFilter();
                setListMode(option.mode);
              }}
              className={cn(
                'inline-flex h-[30px] cursor-pointer items-center gap-1.5 rounded-full border border-border bg-card px-3 text-[13px] font-medium transition-colors hover:bg-sidebar/70',
                listMode === option.mode && 'border-foreground ring-1 ring-foreground'
              )}
            >
              {option.mode === 'waiting' ? <span aria-hidden="true" className="size-2 shrink-0 rounded-full bg-[var(--dot-amber)]" /> : null}
              {option.label}
            </button>
          ))}
        </div>
        <span className="text-xs text-muted-foreground">Buyers' unanswered questions stay on Inbox › Questions.</span>
      </div>

      {view === 'map' ? (
      <Card className="hidden min-[900px]:block py-0 gap-0 overflow-hidden" data-slot="topic-map">
        <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
          <CardTitle className="text-[13.5px] font-semibold">Topic map</CardTitle>
          <span className="text-xs text-muted-foreground">Click a topic to list its answers</span>
        </CardHeader>
        <div className="p-[18px]">
          <div className="grid grid-cols-4 gap-4">
            {TOPICS.map((topic) => {
              const topicEntries = entriesByTopic.get(topic) ?? [];
              const topicWaiting = topicEntries.filter((e) => e.status === 'unconfirmed').length;
              const topicConflicts = topicEntries.filter((e) => (conflictsByEntry.get(e.id) ?? []).length > 0).length;
              const isActive = selectedTopic === topic;
              return (
                <button
                  key={topic}
                  type="button"
                  aria-pressed={isActive}
                  onClick={() => {
                    changeFilter();
                    setSelectedTopic((cur) => (cur === topic ? null : topic));
                  }}
                  className={cn(
                    'flex min-h-[138px] cursor-pointer flex-col gap-1.5 rounded-[10px] border border-border bg-card p-3 text-left transition-[box-shadow,border-color] hover:shadow-[0_2px_8px_rgba(0,0,0,0.08)]',
                    isActive && 'border-[#181b31] ring-1 ring-[#181b31]'
                  )}
                >
                  <div className="flex items-center gap-2 text-[13.5px] font-semibold">
                    <span>{TOPIC_LABELS[topic]}</span>
                    <span className="ml-auto font-mono text-xs font-medium text-muted-foreground tabular-nums">{topicEntries.length}</span>
                  </div>
                  {topicEntries.length > 0 ? (
                    <ul className="flex flex-col gap-[3px] text-xs">
                      {topicEntries.slice(0, 4).map((entry) => (
                        <li key={entry.id} className="flex items-center gap-1.5 min-w-0">
                          <span aria-hidden="true" className="size-1.5 shrink-0 rounded-full" style={{ backgroundColor: entry.status === 'approved' ? '#16a34a' : '#ffc80b' }} />
                          <span className="truncate">{entry.title}</span>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                  {topicEntries.length > 4 ? <span className="text-xs text-muted-foreground">+{topicEntries.length - 4} more</span> : null}
                  {topicWaiting > 0 ? <span className="text-xs font-medium text-amber-800">{topicWaiting} waiting</span> : null}
                  {topicConflicts > 0 ? <span className="flex items-center gap-1.5 text-xs font-medium text-[#dc2626]">! {topicConflicts} {topicConflicts === 1 ? 'conflict' : 'conflicts'}</span> : null}
                </button>
              );
            })}
          </div>
        </div>
        <div className="flex flex-wrap gap-4 px-[18px] pb-[14px] text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5"><span aria-hidden="true" className="size-2 shrink-0 rounded-full bg-[#16a34a]" />Confirmed</span>
          <span className="inline-flex items-center gap-1.5"><span aria-hidden="true" className="size-2 shrink-0 rounded-full bg-[#ffc80b]" />Waiting for Confirm</span>
          <span className="inline-flex items-center gap-1.5 text-[#dc2626]">! Conflict with another answer</span>
        </div>
      </Card>
      ) : (
        <KnowledgeGraph entries={orderedEntries} links={links} selectedId={activeSelectedId} onSelect={selectEntry} />
      )}

      <div className="grid grid-cols-1 min-[900px]:grid-cols-[minmax(0,1fr)_380px] gap-5 items-start">
        <Card className="py-0 gap-0 overflow-hidden" aria-label="Answers">
          <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
            <CardTitle className="text-[13.5px] font-semibold">{listTitle}</CardTitle>
            <span className="text-xs text-muted-foreground tabular-nums">{flatItems.length} {flatItems.length === 1 ? 'answer' : 'answers'}</span>
          </CardHeader>
          {flatItems.length === 0 ? (
            <div className="px-4 py-8 text-center text-sm text-muted-foreground">No answers yet.</div>
          ) : (
            <div>
              {visibleGroups.map((group) => (
                <div key={group.label}>
                  <div className="border-t border-border bg-sidebar px-4 py-1.5 text-[11px] font-medium text-muted-foreground">{group.label}</div>
                  {group.items.map((item) => {
                    const waiting = isWaiting(item);
                    const entry = item.kind === 'entry' ? item.entry : null;
                    const hasConflict = entry ? (conflictsByEntry.get(entry.id) ?? []).length > 0 : false;
                    const relatedCount = entry ? (relatedByEntry.get(entry.id) ?? []).length : 0;
                    return (
                      <button
                        key={item.key}
                        type="button"
                        aria-current={selectedItem?.key === item.key ? 'true' : undefined}
                        onClick={() => chooseItem(item.key)}
                        className={cn('block w-full border-t border-border px-4 py-3 text-left transition-colors cursor-pointer hover:bg-sidebar/70', selectedItem?.key === item.key && 'bg-sidebar')}
                      >
                        <div className="flex items-center gap-2 font-medium">
                          <span className="min-w-0 break-words">{itemTitle(item)}</span>
                          {waiting ? (
                            <Badge variant="outline" className="ml-auto border-amber-300 bg-amber-50 text-amber-950">
                              <span aria-hidden="true" className="size-1.5 rounded-full bg-[var(--dot-amber)]" />
                              Waiting
                            </Badge>
                          ) : (
                            <Badge variant="outline" className="ml-auto border-green-200 bg-green-50 text-green-900">
                              <span aria-hidden="true" className="size-1.5 rounded-full bg-[var(--dot-green)]" />
                              Confirmed
                            </Badge>
                          )}
                        </div>
                        <div className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
                          {entry ? (
                            <span>
                              {hasConflict ? <span className="text-destructive">Conflicts with an answer · </span> : null}
                              {TOPIC_LABELS[entry.topic]} · {relatedCount} related
                            </span>
                          ) : (
                            <span>Product fact · {item.kind === 'fact' && item.fact.value === 'yes' ? 'Yes' : 'No'}</span>
                          )}
                          {isFoodSafety(item) ? (
                            <span className="rounded-full border border-red-200 bg-[var(--destructive-soft)] px-2 text-[11px] font-semibold text-destructive">Food safety</span>
                          ) : null}
                        </div>
                      </button>
                    );
                  })}
                </div>
              ))}
            </div>
          )}
          <div onClickCapture={() => { followKey.current = null; }}>
            <Pagination pages={pages} basePath={KNOWLEDGE_PATH} itemLabel="answers" />
          </div>
        </Card>

        <div ref={panelRef} className="scroll-mt-4 min-[900px]:sticky min-[900px]:top-5">
        <Card className="py-0 gap-0 overflow-hidden" aria-label="Answer detail">
          {!selectedItem ? (
            <div className="px-4 py-8 text-center text-sm text-muted-foreground">Select an answer to view details.</div>
          ) : (
            <>
              <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
                <CardTitle className="text-[13.5px] font-semibold">{itemTitle(selectedItem)}</CardTitle>
                <span className="shrink-0 text-xs text-muted-foreground">{selectedEntry ? TOPIC_LABELS[selectedEntry.topic] : 'Product fact'}</span>
              </CardHeader>
              <div className="flex flex-col gap-3.5 p-4">
                <div>
                  <div className="mb-1.5 text-xs font-semibold uppercase tracking-[0.04em] text-muted-foreground">Buyers get this answer</div>
                  <div className="rounded-md border border-border bg-sidebar/60 px-3 py-2 text-sm break-words">
                    {selectedEntry ? <>“{selectedEntry.answer}”</> : selectedFact?.value === 'yes' ? 'Yes' : 'No'}
                  </div>
                </div>
                {selectedWaiting && isFoodSafety(selectedItem) ? (
                  <div role="note" className="rounded-lg border border-red-200 bg-[var(--destructive-soft)] px-3 py-2.5 text-[13px] text-red-900">
                    {FOOD_SAFETY_NOTE}
                  </div>
                ) : null}
                {selectedConflicts.map((other) => (
                  <div key={other.id} className="rounded-lg border border-red-200 bg-[var(--destructive-soft)] px-3 py-2.5 text-[13px] text-red-900">
                    <div>
                      <span className="font-semibold">Conflicts with:</span>{' '}
                      <button type="button" onClick={() => selectEntry(other.id)} className="font-medium text-red-900 underline underline-offset-2 cursor-pointer">{other.title}</button>
                    </div>
                    <p className="mt-1 break-words">“{other.answer}”</p>
                    <p className="mt-1 text-red-950/80">
                      {settleConfirmsSelected
                        ? 'Settling this also confirms the answer, and Buyers will get it.'
                        : 'Settle it before you confirm.'}
                    </p>
                    <div className="mt-2.5 flex flex-wrap gap-2">
                      <Button type="button" disabled={pending} onClick={() => settleSelected(other, 'keep')}>
                        {settleConfirmsSelected ? 'Keep and confirm this one' : 'Keep this one'}
                      </Button>
                      <Button type="button" variant="outline" disabled={pending} onClick={() => settleSelected(other, 'still_correct')}>
                        {settleConfirmsSelected ? 'Still correct, confirm it' : 'Still correct'}
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        disabled={pending}
                        onClick={undoSelected}
                        className="border-red-200 text-destructive hover:text-destructive"
                      >
                        Stop using
                      </Button>
                    </div>
                  </div>
                ))}
                {selectedEntry ? (
                  <>
                <div>
                  <div className="mb-1.5 text-xs text-muted-foreground">Other ways Buyers ask</div>
                  {selectedWordings.length === 0 ? (
                    <span className="text-[13px] text-muted-foreground">None</span>
                  ) : (
                    <div className="flex flex-wrap gap-1.5">
                      {selectedWordings.map((w, i) => <span key={`${i}-${w}`} className="rounded-full border border-border px-2.5 py-0.5 text-xs">{w}</span>)}
                    </div>
                  )}
                </div>
                <div className="flex items-baseline gap-2 text-[13px]">
                  <span className="shrink-0 text-xs text-muted-foreground">Related</span>
                  {selectedRelated.length === 0 ? (
                    <span className="text-muted-foreground">None</span>
                  ) : (
                    <span className="flex flex-wrap gap-x-1.5 gap-y-0.5">
                      {selectedRelated.map((other, i) => (
                        <span key={other.id}>
                          <button type="button" onClick={() => selectEntry(other.id)} className="text-foreground underline underline-offset-2 cursor-pointer">{other.title}</button>
                          {i < selectedRelated.length - 1 ? ',' : ''}
                        </span>
                      ))}
                    </span>
                  )}
                </div>
                <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-1.5 text-[13px]">
                  <dt className="text-muted-foreground">Status</dt>
                  <dd>{selectedEntry.status === 'approved' ? 'Confirmed, Buyers get this' : 'Waiting for Confirm, Buyers do not get this yet'}</dd>
                  <dt className="text-muted-foreground">Source</dt>
                  <dd className="break-words">{selectedEntry.source || '—'}</dd>
                  <dt className="text-muted-foreground">Check again by</dt>
                  <dd className="tabular-nums">{formatCheckAgainDate(selectedEntry.check_again_on)}</dd>
                </dl>
                <div>
                  <div className="mb-1.5 text-xs text-muted-foreground">History</div>
                  {selectedHistory.length === 0 ? (
                    <p className="text-[12.5px] text-muted-foreground">No history yet.</p>
                  ) : (
                    <ul className="flex flex-col gap-1.5 text-[12.5px]">
                      {selectedHistory.map((item) => (
                        <li key={item.id} className="flex items-baseline gap-2">
                          <span>{ACTION_LABELS[item.action]} by {actorLabel(item.actor)}</span>
                          <span className="ml-auto font-mono text-xs text-muted-foreground tabular-nums whitespace-nowrap">{formatDateTime(item.at)}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                  </>
                ) : (
                  <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-1.5 text-[13px]">
                    <dt className="text-muted-foreground">Status</dt>
                    <dd>{selectedFact?.confirmed ? 'Confirmed, Buyers get this' : 'Already answered. Other Buyers get it only after you confirm it.'}</dd>
                  </dl>
                )}
              </div>
              <div className="flex flex-wrap gap-2 border-t border-border bg-sidebar/60 px-4 py-3.5">
                {selectedWaiting ? (
                  <>
                    <Button
                      type="button"
                      disabled={pending || confirmBlockedByConflict}
                      aria-describedby={confirmBlockedByConflict ? 'confirm-conflict-note' : undefined}
                      onClick={() => confirmSelected(true)}
                    >
                      {pending ? 'Working…' : 'Confirm and next'}
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      disabled={pending || confirmBlockedByConflict}
                      aria-describedby={confirmBlockedByConflict ? 'confirm-conflict-note' : undefined}
                      onClick={() => confirmSelected(false)}
                    >
                      Confirm
                    </Button>
                    <Button type="button" variant="outline" disabled={pending} onClick={undoSelected} className="ml-auto border-red-200 text-destructive hover:text-destructive">
                      Stop using
                    </Button>
                    {confirmBlockedByConflict ? (
                      <p id="confirm-conflict-note" className="w-full text-xs text-muted-foreground">
                        Settle the conflict above first.
                      </p>
                    ) : null}
                  </>
                ) : (
                  <Button type="button" variant="outline" disabled={pending} onClick={undoSelected} className="ml-auto border-red-200 text-destructive hover:text-destructive">
                    {pending ? 'Working…' : 'Undo'}
                  </Button>
                )}
              </div>
              {notice ? (
                <p
                  role={notice.tone === 'error' ? 'alert' : 'status'}
                  className={cn('border-t border-border px-4 py-2.5 text-[13px] break-words', notice.tone === 'error' ? 'text-destructive' : 'text-foreground')}
                >
                  {notice.text}
                </p>
              ) : null}
              <p className="border-t border-border bg-sidebar/60 px-4 py-2.5 text-xs text-muted-foreground tabular-nums">
                {waitingCount > 0 ? `${waitingCount} left to confirm. Buyers get an answer only after you confirm it.` : 'Everything is confirmed.'}
              </p>
            </>
          )}
        </Card>
        </div>
      </div>

      <RecentChanges changes={recentChanges} />
    </>
  );
}
