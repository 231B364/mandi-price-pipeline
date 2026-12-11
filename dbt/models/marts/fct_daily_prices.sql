-- Grain: one row per date x state x market x commodity (accepted rows only).
-- Several varieties on the same day are combined: median of modal prices, overall min/max.
with accepted as (
    select * from {{ ref('int_prices_flagged') }}
    where rejection_reason is null
),

daily as (
    select
        price_date,
        state,
        market,
        commodity,
        mode(district)                   as district,
        median(modal_price)              as modal_price,
        min(min_price)                   as min_price,
        max(max_price)                   as max_price,
        count(*)                         as n_varieties,
        string_agg(distinct source, ',') as sources
    from accepted
    group by 1, 2, 3, 4
)

select
    md5(concat_ws('|', d.price_date, d.state, d.market, d.commodity)) as daily_price_id,
    d.price_date,
    d.state,
    d.district,
    d.market,
    d.commodity,
    round(d.modal_price, 2)  as modal_price,
    d.min_price,
    d.max_price,
    d.n_varieties,
    a.arrivals_tonnes,
    d.sources
from daily d
left join {{ ref('int_arrivals_cleaned') }} a
    on a.arrival_date = d.price_date
   and a.state = d.state
   and a.market = d.market
   and a.commodity = d.commodity
