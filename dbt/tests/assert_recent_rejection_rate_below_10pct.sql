-- Warn if more than 10% of the last 30 days' rows (ignoring duplicates) were rejected.
-- A jump usually means an upstream format change, not bad mandis.
{{ config(severity = 'warn') }}

with recent as (
    select rejection_reason
    from {{ ref('int_prices_flagged') }}
    where price_date > (select max(price_date) from {{ ref('int_prices_flagged') }}) - interval 30 days
      and coalesce(rejection_reason, '') <> 'duplicate'
)

select
    count(*) filter (where rejection_reason is not null) * 1.0 / count(*) as rejection_rate
from recent
having count(*) > 0
   and count(*) filter (where rejection_reason is not null) * 1.0 / count(*) > 0.10
