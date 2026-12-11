-- Grain: one row per state x market x commodity. How reliably does each market report?
with as_of as (
    select max(price_date) as as_of_date from {{ ref('fct_daily_prices') }}
),

ordered as (
    select
        state, market, commodity, price_date,
        price_date - lag(price_date) over (partition by state, market, commodity order by price_date) as gap_days
    from {{ ref('fct_daily_prices') }}
),

summary as (
    select
        state,
        market,
        commodity,
        min(price_date)                         as first_report_date,
        max(price_date)                         as last_report_date,
        count(*)                                as reporting_days,
        coalesce(max(gap_days), 0)              as longest_gap_days,
        count(*) filter (where gap_days > 7)    as gaps_over_week
    from ordered
    group by 1, 2, 3
)

select
    s.*,
    a.as_of_date,
    a.as_of_date - s.last_report_date                                           as days_since_last_report,
    round(s.reporting_days / (s.last_report_date - s.first_report_date + 1), 3)  as coverage_ratio,
    (a.as_of_date - s.last_report_date) >= {{ var('stale_market_days') }}       as is_stale
from summary s
cross join as_of a
