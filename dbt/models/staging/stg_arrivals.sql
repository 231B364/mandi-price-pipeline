select
    source,
    arrival_date,
    trim(state)                         as state,
    trim(district)                      as district,
    trim(market)                        as market_raw,
    {{ market_key('market') }}          as market_key,
    trim(commodity)                     as commodity,
    quantity_tonnes,
    case source when 'ceda' then 1 when 'datagovin' then 2 else 3 end as source_priority,
    loaded_at
from {{ source('raw', 'arrivals') }}
