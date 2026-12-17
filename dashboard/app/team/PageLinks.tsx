import Link from 'next/link';

export type PageLink = { label: string; href: string };

const PAGE_ROUTES = new Set([
  '/inventory',
  '/orders',
  '/offers',
  '/knowledge',
  '/reports',
  '/activity',
  '/questions',
  '/flagged',
  '/signups',
  '/words',
  '/conversations',
]);
const MAX_PAGE_LINKS = 3;

export function PageLinks({ links }: { links?: PageLink[] | null }) {
  const shown = (links ?? []).filter((link) => PAGE_ROUTES.has(link.href)).slice(0, MAX_PAGE_LINKS);
  if (shown.length === 0) {
    return null;
  }
  return (
    <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
      {shown.map((link) => (
        <Link key={link.href} href={link.href} className="text-primary underline underline-offset-2">
          {link.label}
        </Link>
      ))}
    </div>
  );
}
