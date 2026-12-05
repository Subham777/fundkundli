-- The stored history must hold at most one NAV per fund per day.
select code, nav_date, count(*) as navs
from {{ ref('stg_nav') }}
group by all
having count(*) > 1
