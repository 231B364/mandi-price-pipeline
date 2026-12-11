{% test unique_combination_of_columns(model, combination_of_columns) %}
    {%- set cols = combination_of_columns | join(', ') -%}
    select {{ cols }}, count(*) as n
    from {{ model }}
    group by {{ cols }}
    having count(*) > 1
{% endtest %}
