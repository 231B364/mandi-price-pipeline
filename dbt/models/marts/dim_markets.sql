-- Grain: one row per state x market.
with as_of as (
    select max(price_date) as as_of_date from {{ ref('fct_daily_prices') }}
)

select
    md5(concat_ws('|', f.state, f.market))   as market_id,
    f.state,
    f.market,
    mode(f.district)                         as district,
    list_sort(list(distinct f.commodity))    as commodities,
    min(f.price_date)                        as first_report_date,
    max(f.price_date)                        as last_report_date,
    count(distinct f.price_date)             as reporting_days,
    any_value(a.as_of_date)                  as as_of_date
from {{ ref('fct_daily_prices') }} f
cross join as_of a
group by f.state, f.market
