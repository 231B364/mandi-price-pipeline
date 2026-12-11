-- Grain: one row per date x market x commodity where the modal price jumped at least
-- spike_pct_threshold % above the market's own trailing 7-day average (needs >= 3 prior reports).
with with_trailing as (
    select
        *,
        avg(modal_price) over w   as trailing_7d_avg,
        count(*) over w           as trailing_7d_reports
    from {{ ref('fct_daily_prices') }}
    window w as (
        partition by state, market, commodity
        order by price_date
        range between interval 7 days preceding and interval 1 day preceding
    )
)

select
    daily_price_id,
    price_date,
    state,
    market,
    commodity,
    modal_price,
    round(trailing_7d_avg, 2)                              as trailing_7d_avg,
    round(100.0 * (modal_price / trailing_7d_avg - 1), 1)  as pct_above_trailing,
    arrivals_tonnes
from with_trailing
where trailing_7d_reports >= 3
  and modal_price >= trailing_7d_avg * (1 + {{ var('spike_pct_threshold') }} / 100.0)
