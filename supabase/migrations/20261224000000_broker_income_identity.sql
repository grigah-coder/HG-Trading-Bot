-- Additive migration for idempotent publication of broker income events.
-- Existing rows remain unchanged; historical rows without broker_deal_id
-- cannot automatically be deduplicated or assigned a broker event time.
alter table public.trades
  add column if not exists broker_deal_id text,
  add column if not exists event_time timestamptz;

create unique index if not exists trades_broker_deal_id_key
  on public.trades (broker_deal_id);
