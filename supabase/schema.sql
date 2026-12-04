-- ============================================================
-- OrderFlow AI：Supabase 資料庫結構
-- 用法：Supabase 後台 → SQL Editor → New query → 貼上整份 → Run
-- 可以重複執行（全部使用 if not exists / or replace），不會清掉現有資料。
-- ============================================================

-- ---------- 使用者資料（對應 Supabase Auth 的 auth.users）----------
create table if not exists public.profiles (
    id           uuid primary key references auth.users (id) on delete cascade,
    email        text not null,
    display_name text not null default '',
    role         text not null default 'customer' check (role in ('customer', 'admin')),
    created_at   timestamptz not null default now()
);

-- 整個系統只能有一位 admin：由資料庫保證，程式有 bug 也不會出現第二位
create unique index if not exists profiles_one_admin on public.profiles ((role)) where role = 'admin';

-- ---------- 商品 ----------
create table if not exists public.products (
    id               bigint generated always as identity primary key,
    name             text not null check (length(btrim(name)) > 0),
    aliases          text not null default '',
    price            numeric(10, 2) not null check (price >= 0),
    is_available     boolean not null default true,
    min_prep_minutes integer not null default 0 check (min_prep_minutes >= 0)
);
-- 商品名稱不分大小寫不能重複
create unique index if not exists products_name_lower_key on public.products (lower(name));

-- ---------- 訂單 ----------
-- status 的字串要和 config.py 的 STATUS_* 完全一致
create table if not exists public.orders (
    id                 bigint generated always as identity primary key,
    customer_id        uuid not null references public.profiles (id),
    customer_name      text not null default '',
    status             text not null check (status in ('待處理', '製作中', '待取貨', '已完成', '已取消')),
    total_price        numeric(10, 2) not null check (total_price >= 0),
    pickup_time        timestamptz,
    created_at         timestamptz not null default now(),
    estimated_ready_at timestamptz,
    completed_at       timestamptz
);
create index if not exists orders_status_idx   on public.orders (status);
create index if not exists orders_customer_idx on public.orders (customer_id, id desc);
create index if not exists orders_created_idx  on public.orders (created_at);

-- 訂單明細：存下單當時的名稱與單價，之後商家改價或下架，歷史報表才不會錯
create table if not exists public.order_items (
    id           bigint generated always as identity primary key,
    order_id     bigint not null references public.orders (id) on delete cascade,
    product_id   bigint references public.products (id) on delete set null,
    product_name text not null,
    unit_price   numeric(10, 2) not null check (unit_price >= 0),
    quantity     integer not null check (quantity > 0),
    note         text not null default ''
);
create index if not exists order_items_order_idx on public.order_items (order_id);

-- ---------- 對話記錄 ----------
create table if not exists public.messages (
    id          bigint generated always as identity primary key,
    customer_id uuid not null references public.profiles (id) on delete cascade,
    role        text not null check (role in ('user', 'ai', 'merchant')),
    content     text not null,
    created_at  timestamptz not null default now()
);
create index if not exists messages_customer_idx on public.messages (customer_id, id desc);

-- ---------- 草稿訂單（顧客下單到一半的進度）----------
create table if not exists public.drafts (
    customer_id uuid primary key references public.profiles (id) on delete cascade,
    data        jsonb not null,
    updated_at  timestamptz not null default now()
);

-- ---------- 需人工處理 ----------
create table if not exists public.handoffs (
    id          bigint generated always as identity primary key,
    customer_id uuid not null references public.profiles (id) on delete cascade,
    reason      text not null default '',
    resolved    boolean not null default false,
    created_at  timestamptz not null default now()
);
-- 同一位顧客同時只能有一筆未處理的記錄
create unique index if not exists handoffs_one_open_per_customer
    on public.handoffs (customer_id) where not resolved;

-- ---------- 原子建單：訂單與明細在同一個交易裡寫入，不會只寫一半 ----------
create or replace function public.create_order(
    p_customer_id        uuid,
    p_customer_name      text,
    p_items              jsonb,
    p_pickup_time        timestamptz,
    p_total_price        numeric,
    p_estimated_ready_at timestamptz,
    p_created_at         timestamptz default null
) returns bigint
language plpgsql
as $$
declare
    v_order_id bigint;
begin
    if p_items is null or jsonb_typeof(p_items) <> 'array' or jsonb_array_length(p_items) = 0 then
        raise exception 'order must have at least one item' using errcode = '22023';
    end if;

    insert into public.orders
        (customer_id, customer_name, status, total_price, pickup_time, created_at, estimated_ready_at)
    values
        (p_customer_id, coalesce(p_customer_name, ''), '待處理', p_total_price,
         p_pickup_time, coalesce(p_created_at, now()), p_estimated_ready_at)
    returning id into v_order_id;

    insert into public.order_items (order_id, product_id, product_name, unit_price, quantity, note)
    select v_order_id, x.product_id, x.name, x.price, x.qty, coalesce(x.note, '')
    from jsonb_to_recordset(p_items)
         as x (product_id bigint, name text, price numeric, qty integer, note text);

    return v_order_id;
end;
$$;

-- ============================================================
-- 安全：這個 App 只在伺服器端用 service_role 金鑰存取資料庫，瀏覽器不會直接連 Supabase。
-- 所以全部資料表啟用 RLS 且不建立任何 policy（= 預設全部拒絕），
-- 再收回 anon / authenticated 的權限。即使 anon key 外流，也讀不到任何資料。
-- ============================================================
alter table public.profiles    enable row level security;
alter table public.products    enable row level security;
alter table public.orders      enable row level security;
alter table public.order_items enable row level security;
alter table public.messages    enable row level security;
alter table public.drafts      enable row level security;
alter table public.handoffs    enable row level security;

revoke all on public.profiles, public.products, public.orders, public.order_items,
              public.messages, public.drafts, public.handoffs
    from anon, authenticated;

-- 函數預設任何人都能呼叫，要明確收回，只留給 service_role
revoke execute on function public.create_order(uuid, text, jsonb, timestamptz, numeric, timestamptz, timestamptz)
    from public, anon, authenticated;
grant execute on function public.create_order(uuid, text, jsonb, timestamptz, numeric, timestamptz, timestamptz)
    to service_role;
