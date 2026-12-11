-- min <= median <= max must hold for every date/commodity in the spread mart.
select *
from {{ ref('mart_mandi_spread') }}
where not (min_modal_price <= median_modal_price and median_modal_price <= max_modal_price)
