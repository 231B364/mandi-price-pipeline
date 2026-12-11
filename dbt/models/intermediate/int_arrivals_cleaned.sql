-- Arrivals per date/market/commodity (tonnes), deduplicated, negatives removed.
with named as (
    select s.*, n.market
    from {{ ref('stg_arrivals') }} s
    join {{ ref('int_market_names') }} n using (market_key)
),

ranked as (
    select
        *,
        row_number() over (
            partition by arrival_date, state, market, commodity, market_raw
            order by source_priority, loaded_at desc
        ) as dup_rank
    from named
    where quantity_tonnes is not null and quantity_tonnes >= 0
)

select
    arrival_date,
    state,
    market,
    commodity,
    sum(quantity_tonnes) as arrivals_tonnes
from ranked
where dup_rank = 1
group by 1, 2, 3, 4
