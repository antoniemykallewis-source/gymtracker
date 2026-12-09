-- Receipts: lock-screen rest alerts. Run once in the Supabase SQL editor,
-- AFTER turning on the pg_cron and pg_net extensions
-- (Database > Extensions) and AFTER deploying the rest-alert function.
-- Nothing to paste: the database makes the cron secret itself and the
-- function checks against it here, so there is one copy, never typed.
-- This touches nothing that already exists.

-- One pending alert per device.
create table if not exists public.rest_alerts (
  device     text primary key,
  sub        jsonb not null,
  send_at    timestamptz not null,
  title      text not null default 'Rest is up',
  body       text not null default '',
  created_at timestamptz not null default now()
);
create index if not exists rest_alerts_send_at on public.rest_alerts (send_at);

-- Only the rest-alert function (service role) reads or writes it.
alter table public.rest_alerts enable row level security;
revoke all on public.rest_alerts from anon, authenticated;

-- The secret the cron job sends to the function: random, made here.
select vault.create_secret(encode(extensions.gen_random_bytes(32), 'hex'), 'rest_alert_cron')
where not exists (select 1 from vault.secrets where name = 'rest_alert_cron');

-- The function asks this whether what the cron job sent is right.
-- Only the service role (the function) can call it.
create or replace function public.rest_alert_cron_ok(s text)
returns boolean
language sql
security definer
set search_path = ''
as $$
  select coalesce(s, '') <> '' and exists (
    select 1 from vault.decrypted_secrets
    where name = 'rest_alert_cron' and decrypted_secret = s
  );
$$;
revoke all on function public.rest_alert_cron_ok(text) from public, anon, authenticated;
grant execute on function public.rest_alert_cron_ok(text) to service_role;

-- 2026-12-08: the first setup left the placeholder in the vault, so every
-- dispatch was refused. Fixed with:
--   select vault.update_secret((select id from vault.secrets where name = 'rest_alert_cron'),
--                              encode(extensions.gen_random_bytes(32), 'hex'));

-- Every 5 seconds: if an alert is due, ask the function to send it.
-- Nothing is called when nothing is due.
select cron.schedule('rest-alert-dispatch', '5 seconds', $$
  select net.http_post(
    url := 'https://equotivtnvikmqvptnsa.supabase.co/functions/v1/rest-alert',
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'x-cron-secret', (select decrypted_secret from vault.decrypted_secrets where name = 'rest_alert_cron')
    ),
    body := '{"action":"dispatch"}'::jsonb
  )
  where exists (select 1 from public.rest_alerts where send_at <= now() + interval '2 seconds');
$$);

-- Safe to run twice: the table, index and secret are only created once,
-- and scheduling the same job name again just updates it.

-- Checks (run after a minute):
--   select jobname, schedule, active from cron.job;
--   select status, return_message, start_time from cron.job_run_details order by start_time desc limit 5;

-- To remove all of this later:
--   select cron.unschedule('rest-alert-dispatch');
--   drop table if exists public.rest_alerts;
--   delete from vault.secrets where name = 'rest_alert_cron';
--   drop function if exists public.rest_alert_cron_ok(text);
--   (the CRON_SECRET function secret is no longer used and can be deleted)
--   and delete the rest-alert function in Edge Functions.
