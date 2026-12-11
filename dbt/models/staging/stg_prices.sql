-- Typed, trimmed prices with a normalised market key. No rows are dropped here.
select
    source,
    price_date,
    trim(state)                         as state,
    trim(district)                      as district,
    trim(market)                        as market_raw,
    {{ market_key('market') }}          as market_key,
    trim(commodity)                     as commodity,
    coalesce(nullif(trim(variety), ''), 'Other') as variety,
    coalesce(nullif(trim(grade), ''), 'FAQ')     as grade,
    min_price,
    max_price,
    modal_price,
    case source when 'ceda' then 1 when 'datagovin' then 2 else 3 end as source_priority,
    loaded_at
from {{ source('raw', 'prices') }}
