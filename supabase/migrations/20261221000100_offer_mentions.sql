create table public.offer_mentions (
  customer_id uuid not null references public.customers(id) on delete cascade,
  offer_id bigint not null references public.offers(id) on delete cascade,
  mentioned_at timestamptz not null default now(),
  primary key (customer_id, offer_id)
);

create index idx_offer_mentions_offer_id on public.offer_mentions (offer_id);

alter table public.offer_mentions enable row level security;

revoke all on public.offer_mentions from public, anon, authenticated;
grant select on public.offer_mentions to authenticated;
grant all on public.offer_mentions to service_role;
