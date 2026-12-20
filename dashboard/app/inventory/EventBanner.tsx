import Link from 'next/link';
import { formatEventRange, formatMultiplier, type ActiveForecastEvent } from '@/lib/events';

type EventBannerProps = {
  events: readonly ActiveForecastEvent[];
  loadError: boolean;
};

export function EventBanner({ events, loadError }: EventBannerProps) {
  if (loadError) {
    return (
      <p className="text-sm text-muted-foreground" role="status">
        Events could not be loaded.
      </p>
    );
  }
  if (events.length === 0) return null;

  return (
    <section aria-label="Events in the forecast" className="flex flex-col gap-1.5">
      <div className="rounded-lg border border-border bg-muted/40 px-4 py-2.5 text-sm text-foreground">
        <ul className="flex flex-col gap-1">
          {events.map((event) => (
            <li key={event.id} className="leading-snug tabular-nums wrap-anywhere">
              <strong className="font-semibold">{event.name}:</strong>{' '}
              Expected sales are {formatMultiplier(event.multiplier)} times the usual for{' '}
              {event.activeCount === 1 ? '1 product' : `${event.activeCount} products`},{' '}
              {formatEventRange(event.sales_rise_from, event.sales_rise_to)}.
            </li>
          ))}
        </ul>
      </div>
      <p className="text-xs text-muted-foreground">
        To add or change an Event, ask in{' '}
        <Link href="/team" className="underline underline-offset-4 hover:text-foreground">
          Team chat
        </Link>
        .
      </p>
    </section>
  );
}
