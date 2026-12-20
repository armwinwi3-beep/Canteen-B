-- Merchants can void a finished bill (wrong bill, refund, test order).
-- The order is kept with its reason, but status 'voided' is final and is not
-- counted as sales. Apply after order_rpc.sql and expire_orders.sql.

alter table public.orders add column if not exists void_reason text;
alter table public.orders add column if not exists voided_at timestamptz;

create or replace function public.void_order(
  p_order_id uuid,
  p_merchant_id text,
  p_reason text,
  p_restock boolean
) returns jsonb
language plpgsql
set search_path = public
as $$
declare
  v_old text;
  v_order orders%rowtype;
begin
  if coalesce(trim(p_reason), '') = '' then
    raise exception 'reason_required';
  end if;

  select status into v_old from orders
   where id = p_order_id and merchant_id = p_merchant_id
   for update;
  if not found then
    raise exception 'order_not_found';
  end if;

  -- A repeated tap must not return stock twice.
  if v_old = 'voided' then
    select * into v_order from orders where id = p_order_id;
    return jsonb_build_object('changed', false, 'order', to_jsonb(v_order));
  end if;
  if v_old is distinct from 'completed' then
    raise exception 'order_not_completed';
  end if;

  update orders set status = 'voided', void_reason = trim(p_reason), voided_at = now()
   where id = p_order_id returning * into v_order;

  if p_restock then
    update products p set stock = coalesce(p.stock, 0) + i.qty
      from (select product_id, sum(qty)::integer as qty
              from order_items where order_id = p_order_id and product_id is not null
             group by product_id) i
     where p.id = i.product_id and p.merchant_id = p_merchant_id and coalesce(p.is_tracking, false);
  end if;

  return jsonb_build_object('changed', true, 'order', to_jsonb(v_order));
end;
$$;

revoke execute on function public.void_order(uuid, text, text, boolean) from public, anon, authenticated;
grant execute on function public.void_order(uuid, text, text, boolean) to service_role;

-- set_order_status: a voided bill is final too.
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
