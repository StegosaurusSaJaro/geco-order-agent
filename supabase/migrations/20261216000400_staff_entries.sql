alter table public.open_questions alter column conversation_id drop not null;
alter table public.open_questions add column curation_claimed_at timestamptz, add column curated_at timestamptz;
alter table public.open_questions add constraint open_questions_staff_added_check
  check (conversation_id is not null or (kind = 'policy' and answer is not null and answer_sent_at is not null));

create or replace function public.add_staff_entry(p_question text, p_answer text)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_staff_id uuid := auth.uid();
  v_question text := regexp_replace(p_question, '^\s+|\s+$', '', 'g');
  v_answer text := regexp_replace(p_answer, '^\s+|\s+$', '', 'g');
begin
  if v_staff_id is null then
    raise exception using errcode = '42501', message = 'sign-in required to add an entry';
  end if;

  if coalesce(v_question, '') = '' or coalesce(v_answer, '') = '' then
    raise exception using errcode = '22023', message = 'a question and an answer are both needed';
  end if;

  insert into public.open_questions (conversation_id, question, kind, food_safety, answer, answered_by, answered_at, answer_sent_at)
  values (null, v_question, 'policy', false, v_answer, v_staff_id, now(), now());

  return 'added';
end;
$$;

revoke all on function public.add_staff_entry(text, text) from public, anon, service_role;
grant execute on function public.add_staff_entry(text, text) to authenticated;
