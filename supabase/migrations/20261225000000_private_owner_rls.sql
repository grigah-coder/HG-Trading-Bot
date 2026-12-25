-- Restrict bot telemetry to one authenticated Supabase user.
-- The bot writes with the server-side service role (which bypasses RLS).
-- Browser reads require Supabase Auth and are filtered by auth.uid().
--
-- Existing rows keep owner_id=NULL and remain invisible until the bot republishes
-- them with SUPABASE_OWNER_ID configured. Existing policies on these private
-- telemetry tables are intentionally replaced to remove permissive anon reads.

do $$
declare
  table_name text;
  policy_row record;
begin
  foreach table_name in array array['bot_state', 'positions', 'signals', 'trades']
  loop
    if to_regclass('public.' || quote_ident(table_name)) is null then
      raise notice 'Skipping absent table public.%', table_name;
      continue;
    end if;

    execute format(
      'alter table public.%I add column if not exists owner_id uuid',
      table_name
    );
    execute format('alter table public.%I enable row level security', table_name);

    for policy_row in
      select policyname
      from pg_policies
      where schemaname = 'public' and tablename = table_name
    loop
      execute format(
        'drop policy if exists %I on public.%I',
        policy_row.policyname, table_name
      );
    end loop;

    execute format(
      'create policy trading_bot_owner_select on public.%I '
      'for select to authenticated using (owner_id = auth.uid())',
      table_name
    );
    execute format('revoke all on table public.%I from anon', table_name);
    execute format('grant select on table public.%I to authenticated', table_name);
    execute format(
      'create index if not exists %I on public.%I (owner_id)',
      table_name || '_owner_id_idx', table_name
    );
  end loop;
end $$;
