create table public.send_now_requests (
  id bigint generated always as identity primary key,
  customer_id uuid not null references public.customers(id),
  requested_by uuid not null,
  status text not null check (status in ('preparing', 'ready', 'refused', 'confirmed', 'sending', 'sent', 'failed')),
  kind text check (kind in ('offer', 'reminder')),
  offer_id bigint references public.offers(id),
  text text,
  refusal text,
  follow_up_id bigint references public.follow_ups(id) on delete set null,
  created_at timestamptz not null default now(),
  prepared_at timestamptz,
  confirmed_at timestamptz,
  sent_at timestamptz
);

create unique index idx_send_now_requests_open_customer on public.send_now_requests (customer_id) where status in ('preparing', 'ready', 'confirmed', 'sending');
create index idx_send_now_requests_status_created on public.send_now_requests (status, created_at);
create index idx_send_now_requests_customer_sent on public.send_now_requests (customer_id, sent_at desc);

alter table public.send_now_requests enable row level security;
create policy authenticated_select_send_now_requests on public.send_now_requests for select to authenticated using (true);

revoke all on public.send_now_requests from public, anon, authenticated;
revoke all on sequence public.send_now_requests_id_seq from public, anon, authenticated;
grant select on public.send_now_requests to authenticated;
grant all on public.send_now_requests to service_role;
grant usage, select on sequence public.send_now_requests_id_seq to service_role;

alter publication supabase_realtime add table public.send_now_requests;

create or replace function public.request_send_now(p_customer_id uuid)
returns bigint language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  v_staff_id uuid := auth.uid();
  v_id bigint;
begin
  if v_staff_id is null then raise exception using errcode = '42501', message = 'sign-in required to send a follow-up'; end if;
  if p_customer_id is null then raise exception using errcode = '22023', message = 'customer id required'; end if;
  if not exists (select 1 from public.customers where id = p_customer_id) then raise exception using errcode = '22023', message = 'unknown customer'; end if;

  select id into v_id from public.send_now_requests where customer_id = p_customer_id and status in ('preparing', 'ready', 'confirmed', 'sending') limit 1;
  if found then return v_id; end if;

  select id into v_id from public.send_now_requests where customer_id = p_customer_id and (status = 'sent' or (status = 'failed' and follow_up_id is not null)) and coalesce(sent_at, confirmed_at, created_at) > now() - interval '5 minutes' order by coalesce(sent_at, confirmed_at, created_at) desc, id desc limit 1;
  if found then return v_id; end if;

  insert into public.send_now_requests (customer_id, requested_by, status) values (p_customer_id, v_staff_id, 'preparing')
  on conflict (customer_id) where status in ('preparing', 'ready', 'confirmed', 'sending') do nothing
  returning id into v_id;

  if v_id is null then
    select id into v_id from public.send_now_requests where customer_id = p_customer_id and status in ('preparing', 'ready', 'confirmed', 'sending') limit 1;
  end if;
  return v_id;
end;
$$;

revoke all on function public.request_send_now(uuid) from public, anon, service_role;
grant execute on function public.request_send_now(uuid) to authenticated;

create or replace function public.confirm_send_now(p_id bigint)
returns text language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  v_staff_id uuid := auth.uid();
  v_status text;
begin
  if v_staff_id is null then raise exception using errcode = '42501', message = 'sign-in required to send a follow-up'; end if;
  if p_id is null then raise exception using errcode = '22023', message = 'request id required'; end if;

  update public.send_now_requests set status = 'confirmed', confirmed_at = now() where id = p_id and status = 'ready' returning status into v_status;
  if found then return v_status; end if;

  select status into v_status from public.send_now_requests where id = p_id;
  if not found then raise exception using errcode = '22023', message = 'unknown send-now request'; end if;
  return v_status;
end;
$$;

revoke all on function public.confirm_send_now(bigint) from public, anon, service_role;
grant execute on function public.confirm_send_now(bigint) to authenticated;
