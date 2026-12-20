-- Orders still pending/cooking 24 hours after they were placed are marked
-- 'failed' (final, like 'cancelled') and their tracked stock is returned.
-- Runs hourly via pg_cron.

create or replace function public.expire_stale_orders(p_max_age interval default interval '24 hours')
returns integer
language plpgsql
set search_path = public
as $$
declare
  v_ids uuid[];
begin
  -- SKIP LOCKED: an order a merchant is updating right now is left for the next run.
  select coalesce(array_agg(id), '{}') into v_ids from (
    select id from orders
     where status in ('pending', 'cooking') and created_at < now() - p_max_age
     order by id
     for update skip locked
  ) stale;

  if cardinality(v_ids) = 0 then
    return 0;
  end if;

  update products p set stock = coalesce(p.stock, 0) + i.qty
    from (select oi.product_id, o.merchant_id, sum(oi.qty)::integer as qty
            from order_items oi join orders o on o.id = oi.order_id
           where oi.order_id = any(v_ids) and oi.product_id is not null
           group by oi.product_id, o.merchant_id) i
   where p.id = i.product_id and p.merchant_id = i.merchant_id and coalesce(p.is_tracking, false);

  update orders set status = 'failed' where id = any(v_ids);
  return cardinality(v_ids);
end;
$$;

revoke execute on function public.expire_stale_orders(interval) from public, anon, authenticated;
grant execute on function public.expire_stale_orders(interval) to service_role;

-- set_order_status: a failed order is final too.
create or replace function public.set_order_status(p_order_id uuid, p_merchant_id text, p_status text)
returns jsonb
language plpgsql
set search_path = public
as $$
declare
  v_old text;
  v_order orders%rowtype;
begin
  if p_status not in ('pending', 'cooking', 'completed', 'cancelled') then
    raise exception 'invalid_status';
  end if;

  select status into v_old from orders
   where id = p_order_id and merchant_id = p_merchant_id
   for update;
  if not found then
    raise exception 'order_not_found';
  end if;

  if v_old = p_status then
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

  update orders set status = p_status where id = p_order_id returning * into v_order;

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

select cron.schedule('expire-stale-orders', '5 * * * *', $$select public.expire_stale_orders()$$);
