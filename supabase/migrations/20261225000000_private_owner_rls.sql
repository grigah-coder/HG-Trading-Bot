-- Restrict bot telemetry to one authenticated Supabase user.
-- The bot writes with the server-side service role (which bypasses RLS).
-- Browser reads require Supabase Auth and are filtered by auth.uid().
--
-- Existing rows keep owner_id=NULL and remain invisible until the bot republishes
-- them with SUPABASE_OWNER_ID configured. Existing policies on these private
-- telemetry tables are intentionally replaced to remove permissive anon reads.

do $$
declare
  target_table text;
  policy_row record;
begin
  foreach target_table in array array['bot_state', 'positions', 'signals', 'trades']
  loop
    if to_regclass('public.' || quote_ident(target_table)) is null then
      raise notice 'Skipping absent table public.%', target_table;
      continue;
    end if;

    execute format(
      'alter table public.%I add column if not exists owner_id uuid',
      target_table
    );
    execute format('alter table public.%I enable row level security', target_table);

    for policy_row in
      select policyname
      from pg_policies
      where schemaname = 'public' and tablename = target_table
    loop
      execute format(
        'drop policy if exists %I on public.%I',
        policy_row.policyname, target_table
      );
    end loop;

    execute format(
      'create policy trading_bot_owner_select on public.%I '
      'for select to authenticated using (owner_id = auth.uid())',
      target_table
    );
    execute format('revoke all on table public.%I from anon', target_table);
    execute format('grant select on table public.%I to authenticated', target_table);
    execute format(
      'create index if not exists %I on public.%I (owner_id)',
      target_table || '_owner_id_idx', target_table
    );
  end loop;
end $$;
