-- A NAV of zero or below is impossible.
select * from {{ ref('int_nav_clean') }} where nav <= 0
