-- Numbered pickup slots: finished food is 'ready' in a slot until the customer
-- takes it, then the order is 'completed'. A null slot on a ready order means
-- "collect at the counter" (every slot was full).
-- Apply after void_orders.sql, and before deploying the backend that uses it.

begin;

alter table public.orders add column if not exists pickup_slot smallint;

-- Two waiting orders of one store can never share a slot.
create unique index if not exists orders_ready_slot_key
  on public.orders (merchant_id, pickup_slot)
  where status = 'ready' and pickup_slot is not null;

-- Replaced, not overloaded: calls with three arguments keep working.
drop function if exists public.set_order_status(uuid, text, text);

create or replace function public.set_order_status(
  p_order_id uuid,
  p_merchant_id text,
  p_status text,
  p_slot integer default null
) returns jsonb
language plpgsql
set search_path = public
as $$
declare
  v_old text;
  v_old_slot integer;
  v_order orders%rowtype;
begin
  if p_status not in ('pending', 'cooking', 'ready', 'completed', 'cancelled') then
    raise exception 'invalid_status';
  end if;
  if p_slot is not null and (p_status <> 'ready' or p_slot not between 1 and 99) then
    raise exception 'invalid_slot';
  end if;

  select status, pickup_slot into v_old, v_old_slot from orders
   where id = p_order_id and merchant_id = p_merchant_id
   for update;
  if not found then
    raise exception 'order_not_found';
  end if;

  -- A ready order may still move to another slot.
  if v_old = p_status and (p_status <> 'ready' or v_old_slot is not distinct from p_slot) then
    select * into v_order from orders where id = p_order_id;
    return jsonb_build_object('changed', false, 'order', to_jsonb(v_order));
  end if;
  if v_old = 'cancelled' then
    raise exception 'order_cancelled';
  end if;
  if v_old = 'failed' then
    raise exception 'order_failed';
  end if;
  if v_old = 'voided' then
    raise exception 'order_voided';
  end if;

  begin
    update orders set status = p_status, pickup_slot = p_slot
     where id = p_order_id returning * into v_order;
  exception when unique_violation then
    raise exception 'slot_taken';
  end;

  if p_status = 'cancelled' then
    update products p set stock = coalesce(p.stock, 0) + i.qty
      from (select product_id, sum(qty)::integer as qty
              from order_items where order_id = p_order_id and product_id is not null
             group by product_id) i
     where p.id = i.product_id and p.merchant_id = p_merchant_id and coalesce(p.is_tracking, false);
  end if;

  return jsonb_build_object('changed', true, 'order', to_jsonb(v_order));
end;
$$;

revoke all on function public.set_order_status(uuid, text, text, integer) from public, anon, authenticated;
grant execute on function public.set_order_status(uuid, text, text, integer) to service_role;

-- Food that was cooked is a sale even if nobody tapped "collected": close it as
-- completed. Orders never cooked to the end still fail and return their stock.
create or replace function public.expire_stale_orders(p_max_age interval default interval '24 hours')
returns integer
language plpgsql
set search_path = public
as $$
declare
  v_ids uuid[];
  v_closed integer;
begin
  update orders set status = 'completed', pickup_slot = null where id in (
    select id from orders
     where status = 'ready' and created_at < now() - p_max_age
     order by id
     for update skip locked
  );
  get diagnostics v_closed = row_count;

  -- SKIP LOCKED: an order a merchant is updating right now is left for the next run.
  select coalesce(array_agg(id), '{}') into v_ids from (
    select id from orders
     where status in ('pending', 'cooking') and created_at < now() - p_max_age
     order by id
     for update skip locked
  ) stale;

  if cardinality(v_ids) = 0 then
    return v_closed;
  end if;

  update products p set stock = coalesce(p.stock, 0) + i.qty
    from (select oi.product_id, o.merchant_id, sum(oi.qty)::integer as qty
            from order_items oi join orders o on o.id = oi.order_id
           where oi.order_id = any(v_ids) and oi.product_id is not null
           group by oi.product_id, o.merchant_id) i
   where p.id = i.product_id and p.merchant_id = i.merchant_id and coalesce(p.is_tracking, false);

  update orders set status = 'failed' where id = any(v_ids);
  return v_closed + cardinality(v_ids);
end;
$$;

revoke execute on function public.expire_stale_orders(interval) from public, anon, authenticated;
grant execute on function public.expire_stale_orders(interval) to service_role;

commit;

-- Make the API see the new function signature at once.
notify pgrst, 'reload schema';
