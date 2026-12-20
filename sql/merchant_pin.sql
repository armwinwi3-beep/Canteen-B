-- 4-digit PIN login for merchant accounts. Run once, before deploying the backend that uses it.
begin;

alter table public.staff_accounts
  add column if not exists pin_hash text,
  add column if not exists pin_failed_attempts integer not null default 0,
  add column if not exists pin_locked_until timestamptz;

-- Counts the attempt before the PIN is checked, under a row lock, so parallel
-- guesses cannot get past the limit. The backend resets the count on success.
-- Every 5th failure locks the store: 15 min, then 30, 60, ... up to 24 hours.
create or replace function public.begin_pin_attempt(p_store_id text)
returns jsonb
language plpgsql
set search_path = public
as $$
declare
  v_account staff_accounts%rowtype;
  v_attempts integer;
  v_locked_until timestamptz;
begin
  select * into v_account from staff_accounts
   where store_id = p_store_id and role = 'merchant' for update;
  if not found then
    return jsonb_build_object('status', 'not_found');
  end if;
  if v_account.pin_hash is null then
    return jsonb_build_object('status', 'no_pin');
  end if;
  if v_account.pin_locked_until > now() then
    return jsonb_build_object('status', 'locked',
      'retry_after', ceil(extract(epoch from v_account.pin_locked_until - now()))::integer);
  end if;

  v_attempts := v_account.pin_failed_attempts + 1;
  if v_attempts % 5 = 0 then
    v_locked_until := now() + least(
      interval '15 minutes' * power(2, least(v_attempts / 5 - 1, 10)), interval '24 hours');
  end if;
  update staff_accounts
     set pin_failed_attempts = v_attempts, pin_locked_until = v_locked_until
   where user_id = v_account.user_id;

  return jsonb_build_object(
    'status', 'check',
    'user_id', v_account.user_id,
    'email', v_account.email,
    'pin_hash', v_account.pin_hash,
    'remaining', case when v_locked_until is null then 5 - v_attempts % 5 else 0 end,
    'retry_after', coalesce(ceil(extract(epoch from v_locked_until - now()))::integer, 0));
end;
$$;

-- Only the backend (service role) may call this; never the browser.
revoke all on function public.begin_pin_attempt(text) from public, anon, authenticated;
grant execute on function public.begin_pin_attempt(text) to service_role;

commit;
