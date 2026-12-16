create table public.knowledge_links (
  from_id bigint not null references public.knowledge_entries(id),
  to_id bigint not null references public.knowledge_entries(id),
  kind text not null check (kind in ('conflicts_with')),
  created_at timestamptz not null default now(),
  primary key (from_id, to_id, kind),
  check (from_id <> to_id)
);

create index knowledge_links_to_id_idx on public.knowledge_links (to_id);

alter table public.knowledge_links enable row level security;
create policy authenticated_select_knowledge_links on public.knowledge_links for select to authenticated using (true);

revoke all on public.knowledge_links from public, anon, authenticated;
grant select on public.knowledge_links to authenticated;
grant all on public.knowledge_links to service_role;
