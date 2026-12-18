create table public.change_cards (
  id bigint generated always as identity primary key,
  goal_id bigint not null references public.goals(id),
  kind text not null check (kind in ('stock', 'minimum_stock', 'event', 'follow_ups', 'supplier_order_arrived')),
  target_id text check (char_length(target_id) <= 200),
  target_label text not null check (char_length(target_label) between 1 and 200),
  summary text not null check (char_length(summary) between 1 and 500),
  old_value jsonb,
  new_value jsonb not null,
  status text not null default 'pending' check (status in ('pending', 'done', 'stale', 'refused', 'cancelled')),
  reason text check (char_length(reason) <= 300),
  confirmed_by uuid,
  confirmed_at timestamptz,
  created_at timestamptz not null default now(),
  check ((status = 'pending') = (confirmed_by is null and confirmed_at is null)),
  check (kind = 'event' or target_id is not null)
);

alter table public.customers
  add column follow_ups_stopped_by text check (follow_ups_stopped_by in ('buyer', 'staff'));

update public.customers set follow_ups_stopped_by = 'buyer' where follow_ups_stopped_at is not null;

create index idx_change_cards_goal_id on public.change_cards (goal_id);

alter table public.change_cards enable row level security;
create policy authenticated_select_change_cards on public.change_cards for select to authenticated using (true);

revoke all on public.change_cards from public, anon, authenticated;
revoke all on sequence public.change_cards_id_seq from public, anon, authenticated;
grant select on public.change_cards to authenticated;
grant all on public.change_cards to service_role;
grant usage, select on sequence public.change_cards_id_seq to service_role;

alter publication supabase_realtime add table public.change_cards;

create or replace function public.apply_change_card(p_card_id bigint)
returns jsonb language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  v_staff_id uuid := auth.uid();
  v_max_count constant numeric := 1000000;
  v_max_multiplier constant numeric := 1000;
  v_max_name_length constant int := 120;
  v_card public.change_cards%rowtype;
  v_result text;
  v_reason text;
  v_current numeric;
  v_old numeric;
  v_new numeric;
  v_paused boolean;
  v_stopped_by text;
  v_event public.events%rowtype;
  v_current_json jsonb;
  v_lines jsonb;
  v_name text;
  v_starts date;
  v_ends date;
  v_rise_from date;
  v_rise_to date;
  v_multiplier numeric;
  v_skus text[];
begin
  if v_staff_id is null then raise exception using errcode = '42501', message = 'sign-in required to confirm a change'; end if;
  if p_card_id is null then raise exception using errcode = '22023', message = 'change card id required'; end if;

  select * into v_card from public.change_cards where id = p_card_id for update;
  if not found then raise exception using errcode = '22023', message = 'unknown change card'; end if;

  if v_card.status <> 'pending' then
    return jsonb_build_object(
      'result', initcap(v_card.status),
      'reason', case when v_card.status = 'done' then 'Already applied.' else coalesce(v_card.reason, '') end
    );
  end if;

  begin
    if v_card.kind in ('stock', 'minimum_stock') then
      if jsonb_typeof(v_card.old_value) is distinct from 'number' then
        v_result := 'Refused'; v_reason := 'The card has no old value.';
      else
        v_old := (v_card.old_value #>> '{}')::numeric;
        if v_card.kind = 'stock' then
          select stock_qty into v_current from public.products where sku = v_card.target_id for update;
        else
          select min_stock into v_current from public.products where sku = v_card.target_id for update;
        end if;
        if not found then
          v_result := 'Stale'; v_reason := 'The product no longer exists.';
        elsif v_current <> v_old then
          v_result := 'Stale'; v_reason := 'The value changed since the card was made.';
        elsif jsonb_typeof(v_card.new_value) is distinct from 'number' then
          v_result := 'Refused'; v_reason := 'The new value must be a number.';
        else
          v_new := (v_card.new_value #>> '{}')::numeric;
          if v_new < 0 or v_new > v_max_count or v_new <> trunc(v_new) then
            v_result := 'Refused'; v_reason := 'The new value must be a whole number from 0 to 1000000.';
          else
            if v_card.kind = 'stock' then
              update public.products set stock_qty = v_new where sku = v_card.target_id;
            else
              update public.products set min_stock = v_new where sku = v_card.target_id;
            end if;
            v_result := 'Done'; v_reason := 'Applied.';
          end if;
        end if;
      end if;

    elsif v_card.kind = 'follow_ups' then
      select (follow_ups_stopped_at is not null), coalesce(follow_ups_stopped_by, 'buyer') into v_paused, v_stopped_by from public.customers where id = v_card.target_id::uuid for update;
      if not found then
        v_result := 'Stale'; v_reason := 'The Account no longer exists.';
      elsif jsonb_typeof(v_card.old_value -> 'paused') is distinct from 'boolean' or (v_card.old_value ->> 'paused')::boolean <> v_paused then
        v_result := 'Stale'; v_reason := 'The follow-up setting changed since the card was made.';
      elsif jsonb_typeof(v_card.new_value -> 'paused') is distinct from 'boolean' then
        v_result := 'Refused'; v_reason := 'The new value must be paused or resumed.';
      elsif not (v_card.new_value ->> 'paused')::boolean and v_paused and v_stopped_by = 'buyer' then
        v_result := 'Refused'; v_reason := 'The Buyer turned follow-ups off. Only they can turn them back on.';
      else
        update public.customers
        set follow_ups_stopped_at = case when (v_card.new_value ->> 'paused')::boolean then coalesce(follow_ups_stopped_at, now()) else null end,
            follow_ups_stopped_by = case when (v_card.new_value ->> 'paused')::boolean then coalesce(follow_ups_stopped_by, 'staff') else null end
        where id = v_card.target_id::uuid;
        v_result := 'Done'; v_reason := 'Applied.';
      end if;

    elsif v_card.kind = 'supplier_order_arrived' then
      perform 1 from public.supplier_orders where id = v_card.target_id::bigint for update;
      if not found then
        v_result := 'Stale'; v_reason := 'The supplier order no longer exists.';
      else
        select coalesce(jsonb_agg(jsonb_build_object('sku', sol.sku, 'qty', coalesce(sol.approved_packs, sol.drafted_packs) * sol.pack_size) order by sol.sku), '[]'::jsonb)
        into v_lines
        from public.supplier_order_lines sol
        where sol.supplier_order_id = v_card.target_id::bigint;
        if not exists (select 1 from public.supplier_orders where id = v_card.target_id::bigint and status = 'sent')
           or v_card.old_value -> 'lines' is distinct from v_lines then
          v_result := 'Stale'; v_reason := 'The supplier order changed since the card was made.';
        elsif v_card.new_value ->> 'status' is distinct from 'received' then
          v_result := 'Refused'; v_reason := 'The only change allowed is marking the order arrived.';
        else
          perform public.receive_supplier_order(v_card.target_id::bigint, v_lines);
          v_result := 'Done'; v_reason := 'Applied.';
        end if;
      end if;

    elsif v_card.kind = 'event' then
      if v_card.target_id is null then
        if exists (
          select 1 from public.events
          where lower(name) = lower(btrim(v_card.new_value ->> 'name'))
            and starts_on::text = v_card.new_value ->> 'starts_on'
            and ends_on::text = v_card.new_value ->> 'ends_on'
        ) then
          v_result := 'Stale'; v_reason := 'That Event was added since the card was made.';
        end if;
      else
        select * into v_event from public.events where id = v_card.target_id::bigint for update;
        if not found then
          v_result := 'Stale'; v_reason := 'The Event no longer exists.';
        else
          v_current_json := jsonb_build_object(
            'name', v_event.name, 'starts_on', v_event.starts_on, 'ends_on', v_event.ends_on,
            'sales_rise_from', v_event.sales_rise_from, 'sales_rise_to', v_event.sales_rise_to,
            'multiplier', v_event.multiplier, 'affected_skus', to_jsonb(v_event.affected_skus)
          );
          if v_current_json is distinct from v_card.old_value then
            v_result := 'Stale'; v_reason := 'The Event changed since the card was made.';
          end if;
        end if;
      end if;

      if v_result is null then
        if jsonb_typeof(v_card.new_value) is distinct from 'object'
           or jsonb_typeof(v_card.new_value -> 'affected_skus') is distinct from 'array'
           or jsonb_typeof(v_card.new_value -> 'multiplier') is distinct from 'number' then
          v_result := 'Refused'; v_reason := 'The Event values are not allowed.';
        else
          v_name := btrim(v_card.new_value ->> 'name');
          v_starts := (v_card.new_value ->> 'starts_on')::date;
          v_ends := (v_card.new_value ->> 'ends_on')::date;
          v_rise_from := (v_card.new_value ->> 'sales_rise_from')::date;
          v_rise_to := (v_card.new_value ->> 'sales_rise_to')::date;
          v_multiplier := (v_card.new_value ->> 'multiplier')::numeric;
          select coalesce(array_agg(s.sku order by s.ord), '{}') into v_skus
          from jsonb_array_elements_text(v_card.new_value -> 'affected_skus') with ordinality as s(sku, ord);
          if v_name is null or char_length(v_name) not between 1 and v_max_name_length
             or v_ends < v_starts or v_rise_to < v_rise_from
             or v_multiplier <= 0 or v_multiplier >= v_max_multiplier
             or exists (select 1 from unnest(v_skus) as s(sku) where not exists (select 1 from public.products p where p.sku = s.sku)) then
            v_result := 'Refused'; v_reason := 'The Event values are not allowed.';
          elsif v_card.target_id is null then
            insert into public.events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus, created_by)
            values (v_name, v_starts, v_ends, v_rise_from, v_rise_to, v_multiplier, v_skus, v_staff_id);
            v_result := 'Done'; v_reason := 'Applied.';
          else
            update public.events
            set name = v_name, starts_on = v_starts, ends_on = v_ends, sales_rise_from = v_rise_from,
                sales_rise_to = v_rise_to, multiplier = v_multiplier, affected_skus = v_skus
            where id = v_card.target_id::bigint;
            v_result := 'Done'; v_reason := 'Applied.';
          end if;
        end if;
      end if;
    end if;
  exception
    when data_exception or integrity_constraint_violation then
      v_result := 'Refused'; v_reason := 'The value is not allowed.';
  end;

  update public.change_cards
  set status = lower(v_result), reason = v_reason, confirmed_by = v_staff_id, confirmed_at = now()
  where id = p_card_id;

  return jsonb_build_object('result', v_result, 'reason', v_reason);
end;
$$;

revoke all on function public.apply_change_card(bigint) from public, anon, service_role;
grant execute on function public.apply_change_card(bigint) to authenticated;

create or replace function public.cancel_change_card(p_card_id bigint)
returns jsonb language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  v_staff_id uuid := auth.uid();
  v_card public.change_cards%rowtype;
begin
  if v_staff_id is null then raise exception using errcode = '42501', message = 'sign-in required to cancel a change'; end if;
  if p_card_id is null then raise exception using errcode = '22023', message = 'change card id required'; end if;

  select * into v_card from public.change_cards where id = p_card_id for update;
  if not found then raise exception using errcode = '22023', message = 'unknown change card'; end if;

  if v_card.status <> 'pending' then
    return jsonb_build_object(
      'result', initcap(v_card.status),
      'reason', case when v_card.status = 'done' then 'Already applied.' else coalesce(v_card.reason, '') end
    );
  end if;

  update public.change_cards
  set status = 'cancelled', reason = 'Cancelled.', confirmed_by = v_staff_id, confirmed_at = now()
  where id = p_card_id;

  return jsonb_build_object('result', 'Cancelled', 'reason', 'Cancelled.');
end;
$$;

revoke all on function public.cancel_change_card(bigint) from public, anon, service_role;
grant execute on function public.cancel_change_card(bigint) to authenticated;
