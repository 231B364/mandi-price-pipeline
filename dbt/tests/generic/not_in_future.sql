{# One day of slack: mandis report in IST while CI servers run on UTC. #}
{% test not_in_future(model, column_name) %}
    select *
    from {{ model }}
    where {{ column_name }} > current_date + interval 1 day
{% endtest %}
