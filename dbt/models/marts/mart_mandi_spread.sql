-- Grain: one row per date x commodity. How far apart are prices across mandis on the same day?
-- A wide spread suggests transport/storage frictions (or an arbitrage opportunity).
select
    price_date,
    commodity,
    count(*)                                                        as n_markets,
    round(median(modal_price), 2)                                   as median_modal_price,
    min(modal_price)                                                as min_modal_price,
    max(modal_price)                                                as max_modal_price,
    max(modal_price) - min(modal_price)                             as spread_abs,
    round(100.0 * (max(modal_price) / min(modal_price) - 1), 2)     as spread_pct,
    arg_min(market || ', ' || state, modal_price)                   as cheapest_market,
    arg_max(market || ', ' || state, modal_price)                   as costliest_market
from {{ ref('fct_daily_prices') }}
where modal_price > 0
group by 1, 2
having count(*) >= 3
