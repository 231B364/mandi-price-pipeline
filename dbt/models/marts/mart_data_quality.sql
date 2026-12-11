-- Grain: one row per month x commodity x source x status.
-- status = 'accepted' or the rejection reason. Shows what the cleaning layer removed and why.
select
    date_trunc('month', price_date)::date        as report_month,
    commodity,
    source,
    coalesce(rejection_reason, 'accepted')       as status,
    count(*)                                     as n_rows
from {{ ref('int_prices_flagged') }}
group by 1, 2, 3, 4
