-- Grain: one row per commodity x year x month.
-- seasonal_index = month average / that year's average (1.20 = 20% above the year's norm),
-- which removes inflation and year-level shocks so months can be compared across years.
with national_daily as (
    select price_date, commodity, median(modal_price) as modal_price
    from {{ ref('fct_daily_prices') }}
    group by 1, 2
),

monthly as (
    select
        commodity,
        year(price_date)    as year,
        month(price_date)   as month,
        avg(modal_price)    as avg_modal_price,
        count(*)            as n_days
    from national_daily
    group by 1, 2, 3
),

yearly as (
    select commodity, year, avg(avg_modal_price) as year_avg, count(*) as n_months
    from monthly
    group by 1, 2
)

select
    m.commodity,
    m.year,
    m.month,
    round(m.avg_modal_price, 2)                as avg_modal_price,
    m.n_days,
    round(m.avg_modal_price / y.year_avg, 3)   as seasonal_index,
    y.n_months = 12                            as is_complete_year
from monthly m
join yearly y using (commodity, year)
