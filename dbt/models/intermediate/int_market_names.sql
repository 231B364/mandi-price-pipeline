-- One canonical display name per market key.
-- 1) explicit mapping from seeds/market_aliases.csv (renames, e.g. Lasalgaon(Niphad) -> Lasalgaon)
-- 2) otherwise the most common raw spelling seen for that key
with spellings as (
    select market_key, market_raw from {{ ref('stg_prices') }}
    union all
    select market_key, market_raw from {{ ref('stg_arrivals') }}
),

most_common as (
    select market_key, mode(market_raw) as common_spelling, count(distinct market_raw) as n_spellings
    from spellings
    group by market_key
)

select
    m.market_key,
    coalesce(a.canonical_market, m.common_spelling) as market,
    m.n_spellings,
    a.canonical_market is not null                  as is_mapped_alias
from most_common m
left join {{ ref('market_aliases') }} a on a.alias_key = m.market_key
