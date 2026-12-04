begin;

create table public.shared_reports (
    id uuid primary key default gen_random_uuid(),
    report_id uuid not null,
    owner_key text not null,
    title text not null check (char_length(title) between 1 and 300),
    markdown text not null check (char_length(markdown) between 1 and 60000),
    created_at timestamptz not null default now(),
    unique (report_id, owner_key)
);

alter table public.shared_reports enable row level security;
revoke all on table public.shared_reports from public, anon, authenticated;
grant select, insert, delete on table public.shared_reports to service_role;

commit;
