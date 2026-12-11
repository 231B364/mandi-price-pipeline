{# Fails for rows where the tested (modal) price is outside [min_column, max_column]. #}
{% test price_range_consistent(model, column_name, min_column, max_column) %}
    select *
    from {{ model }}
    where {{ column_name }} < {{ min_column }}
       or {{ column_name }} > {{ max_column }}
       or {{ min_column }} > {{ max_column }}
{% endtest %}
