{#
  Normalise a market name to a matching key:
    'Lasalgaon(Niphad)' -> 'lasalgaon(niphad)' -> 'lasalgaonniphad'
    'BANGALORE APMC'    -> 'bangalore'
  Bracketed parts are kept (they often distinguish real sub-yards) and mapped
  explicitly in seeds/market_aliases.csv when they are just renames.
#}
{% macro market_key(col) -%}
    regexp_replace(
        regexp_replace(lower(trim({{ col }})), '\s+apmc$|\s+mandi$|\s+market$', ''),
        '[^a-z0-9]', '', 'g'
    )
{%- endmacro %}
