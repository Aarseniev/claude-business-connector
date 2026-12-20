-- Safe to run again. Run as the database owner.
-- Two logins use this database: "connector" (the server) and "erp_reader" (can only read business data).
create schema if not exists app;
create schema if not exists erp;

-- People, sign-in and permissions ------------------------------------------------------------
create table if not exists app.workspaces (id text primary key, expires_at timestamptz);
insert into app.workspaces values ('main', null) on conflict do nothing;

create table if not exists app.users (
  id bigint generated always as identity primary key,
  workspace text not null default 'main' references app.workspaces on delete cascade,
  email text not null, name text not null,
  role text not null check (role in ('viewer','sales','manager')),
  password_hash text, active boolean not null default true,
  created_at timestamptz not null default now(),
  unique (workspace, email));

create table if not exists app.clients (id text primary key, data jsonb not null, created_at timestamptz not null default now());

-- Every secret is stored as a hash. kind: login (browser), request (sign-in in progress), code, access, refresh
create table if not exists app.grants (
  hash text primary key, kind text not null check (kind in ('login','request','code','access','refresh')),
  user_id bigint references app.users on delete cascade, client_id text references app.clients on delete cascade,
  family text, scopes text[] not null default '{}', resource text, data jsonb not null default '{}',
  expires_at timestamptz not null, used_at timestamptz);
create index if not exists grants_family on app.grants (family);
create index if not exists grants_expires on app.grants (expires_at);

-- CRM (used when no Google Sheet is connected) -------------------------------------------------
create table if not exists app.contacts (
  workspace text not null references app.workspaces on delete cascade, id text not null,
  company text not null, name text not null, email text not null default '', phone text not null default '',
  status text not null default 'new' check (status in ('new','talking','quote sent','won','lost')),
  owner text not null default '', next_step text not null default '', next_date date,
  primary key (workspace, id));
create table if not exists app.notes (
  id bigint generated always as identity primary key, workspace text not null, contact_id text not null,
  at timestamptz not null default now(), author text not null, text text not null,
  foreign key (workspace, contact_id) references app.contacts on delete cascade);
create index if not exists notes_contact on app.notes (workspace, contact_id, at desc);
create table if not exists app.drafts (
  id bigint generated always as identity primary key, workspace text not null references app.workspaces on delete cascade,
  at timestamptz not null default now(), to_email text not null, subject text not null, body text not null);

-- Changes wait here until a person approves them -----------------------------------------------
create table if not exists app.changes (
  id text primary key, workspace text not null references app.workspaces on delete cascade,
  user_id bigint not null references app.users on delete cascade,
  kind text not null check (kind in ('update_contact','new_contact','add_note','email_draft')),
  target text, title text not null, before jsonb not null default '{}', after jsonb not null,
  status text not null default 'waiting' check (status in ('waiting','working','done','rejected','failed')),
  result text not null default '', created_at timestamptz not null default now(),
  decided_by text, decided_at timestamptz);
create index if not exists changes_waiting on app.changes (workspace, status, created_at desc);

-- Every call, also the refused ones. The server can add rows here but not change or delete them --
create table if not exists app.activity (
  id bigint generated always as identity primary key, at timestamptz not null default now(),
  workspace text not null references app.workspaces on delete cascade, user_id bigint, who text not null, role text not null,
  via text not null default '', action text not null, details jsonb not null default '{}',
  outcome text not null check (outcome in ('ok','refused','error')), message text not null default '', ms int not null default 0);
create index if not exists activity_user on app.activity (user_id, at desc);
create index if not exists activity_space on app.activity (workspace, at desc);

create table if not exists app.demo_spend (day date primary key, usd numeric not null);

-- A visitor of the public demo gets a private copy of the demo CRM for one day
create or replace function app.open_demo(p_id text) returns void language sql security definer set search_path = app, pg_temp as $$
  insert into workspaces values (p_id, now() + interval '1 day');
  insert into contacts select p_id, id, company, name, email, phone, status, owner, next_step, next_date from contacts where workspace = 'main';
  insert into notes (workspace, contact_id, at, author, text) select p_id, contact_id, at, author, text from notes where workspace = 'main' order by id;
$$;

-- The only way the server can remove anything: expired sign-ins and expired demo copies
create or replace function app.clean_up() returns void language sql security definer set search_path = app, pg_temp as $$
  delete from workspaces where expires_at < now();
  delete from grants where expires_at < now() - interval '1 day';
  delete from clients c where created_at < now() - interval '1 day' and not exists (select 1 from grants g where g.client_id = c.id);
$$;

-- ERP: orders, stock and invoices. For a real client these are views on top of their own tables ---
create table if not exists erp.customers (id text primary key, name text not null, city text not null, state text not null, email text not null, payment_days int not null);
create table if not exists erp.products (sku text primary key, name text not null, category text not null, price numeric(10,2) not null,
  in_stock int not null, reorder_at int not null, arriving int not null default 0, arriving_on date);
create table if not exists erp.orders (number text primary key, customer_id text not null references erp.customers, ordered_on date not null,
  status text not null check (status in ('open','packed','shipped','delivered','cancelled')), shipped_on date, tracking text);
create table if not exists erp.order_lines (order_number text not null references erp.orders, sku text not null references erp.products,
  quantity int not null, price numeric(10,2) not null, primary key (order_number, sku));
create table if not exists erp.invoices (number text primary key, order_number text not null references erp.orders, customer_id text not null references erp.customers,
  issued_on date not null, due_on date not null, total numeric(12,2) not null, paid numeric(12,2) not null default 0);
create index if not exists orders_customer on erp.orders (customer_id, ordered_on desc);
create index if not exists invoices_due on erp.invoices (due_on) where paid < total;

-- Permissions -----------------------------------------------------------------------------------
do $$ begin
  if not exists (select from pg_roles where rolname = 'connector') then create role connector login; end if;
  if not exists (select from pg_roles where rolname = 'erp_reader') then create role erp_reader login; end if;
end $$;
revoke all on all tables in schema app, erp from connector, erp_reader;
revoke all on all functions in schema app from public;
grant usage on schema app to connector;
grant select, insert, update on app.users, app.clients, app.grants, app.contacts, app.changes, app.demo_spend to connector;
grant select, insert on app.workspaces, app.notes, app.drafts, app.activity to connector;
grant execute on function app.open_demo(text), app.clean_up() to connector;
grant usage on schema erp to erp_reader;
grant select on all tables in schema erp to erp_reader;
alter role erp_reader set default_transaction_read_only = on;
alter role erp_reader set statement_timeout = '5s';
alter role connector set statement_timeout = '10s';
