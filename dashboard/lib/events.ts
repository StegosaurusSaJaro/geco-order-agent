export type EventRow = {
  id: number;
  name: string;
  sales_rise_from: string;
  sales_rise_to: string;
  multiplier: number | string;
  affected_skus: string[] | null;
};

export type ActiveForecastEvent = EventRow & {
  activeCount: number;
};

const PERIOD_START_OFFSET_DAYS = 1;
const DAYS_IN_WEEK = 7;

const MANILA_DAY_FORMATTER = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Manila',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

const MONTH_LABELS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'] as const;

export function manilaToday(now = new Date()): string {
  return MANILA_DAY_FORMATTER.format(now);
}

export function addDays(isoDay: string, days: number): string {
  const date = new Date(`${isoDay}T00:00:00.000Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

export function eventsInForecast(events: readonly EventRow[], today: string): EventRow[] {
  const periodStart = addDays(today, PERIOD_START_OFFSET_DAYS);
  const periodEnd = addDays(today, DAYS_IN_WEEK);
  return events
    .filter((event) => event.sales_rise_from <= periodEnd && event.sales_rise_to >= periodStart)
    .sort((a, b) => a.sales_rise_from.localeCompare(b.sales_rise_from) || a.id - b.id);
}

export function buildForecastEvents(
  events: readonly EventRow[],
  activeSkuSet: ReadonlySet<string>,
  today = manilaToday()
): {
  activeEvents: ActiveForecastEvent[];
  eventsBySku: Map<string, { id: number; name: string }[]>;
} {
  const activeEvents: ActiveForecastEvent[] = [];
  const eventsBySku = new Map<string, { id: number; name: string }[]>();

  for (const event of eventsInForecast(events, today)) {
    const activeSkus = Array.from(new Set((event.affected_skus ?? []).filter((sku) => activeSkuSet.has(sku))));
    if (activeSkus.length === 0) continue;
    activeEvents.push({ ...event, activeCount: activeSkus.length });
    for (const sku of activeSkus) {
      const list = eventsBySku.get(sku) ?? [];
      list.push({ id: event.id, name: event.name });
      eventsBySku.set(sku, list);
    }
  }
  return { activeEvents, eventsBySku };
}

export function formatMultiplier(value: number | string): string {
  return String(Number(value));
}

function formatIsoDay(isoDay: string, includeYear: boolean): string {
  const [year, month, day] = isoDay.split('-');
  const base = `${Number(day)} ${MONTH_LABELS[Number(month) - 1] ?? month}`;
  return includeYear ? `${base} ${year}` : base;
}

export function formatEventRange(from: string, to: string): string {
  const includeYear = from.slice(0, 4) !== to.slice(0, 4);
  return `${formatIsoDay(from, includeYear)} to ${formatIsoDay(to, includeYear)}`;
}
