-- Every staged price row with a canonical market and a rejection_reason (NULL = accepted).
-- Rules are applied in order; the first one that matches wins:
--   duplicate          same date/market/commodity/variety/grade from a lower-priority source or older load
--   missing_price      modal price is NULL
--   non_positive_price modal price <= 0
--   inconsistent_range not (min <= modal <= max)
--   outlier            modal is > outlier_ratio x (or < 1/outlier_ratio x) the +/-15 day rolling median
with named as (
    select
        s.*,
        n.market
    from {{ ref('stg_prices') }} s
    join {{ ref('int_market_names') }} n using (market_key)
),

ranked as (
    select
        *,
        row_number() over (
            partition by price_date, state, market, commodity, variety, grade
            order by source_priority, loaded_at desc
        ) as dup_rank
    from named
),

rule_flags as (
    select
        *,
        case
            when dup_rank > 1                                    then 'duplicate'
            when modal_price is null                             then 'missing_price'
            when modal_price <= 0                                then 'non_positive_price'
            when min_price > max_price
              or modal_price < min_price
              or modal_price > max_price                         then 'inconsistent_range'
        end as rule_reason
    from ranked
),

with_median as (
    select
        *,
        median(case when rule_reason is null then modal_price end) over (
            partition by state, market, commodity
            order by price_date
            range between interval 15 days preceding and interval 15 days following
        ) as rolling_median_modal
    from rule_flags
)

select
    source,
    price_date,
    state,
    district,
    market,
    market_raw,
    commodity,
    variety,
    grade,
    min_price,
    max_price,
    modal_price,
    rolling_median_modal,
    loaded_at,
    coalesce(
        rule_reason,
        case
            when rolling_median_modal > 0
             and (modal_price > rolling_median_modal * {{ var('outlier_ratio') }}
               or modal_price < rolling_median_modal / {{ var('outlier_ratio') }})
            then 'outlier'
        end
    ) as rejection_reason
from with_median
