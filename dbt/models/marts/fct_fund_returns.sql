-- Trailing compound annual returns, defined as in pipeline/series.py trailing_return: from the latest NAV back to
-- the last NAV on or before the same date N years earlier, provided that NAV is no more than 7 days older.
with latest as (
    select code, max(nav_date) as end_date, arg_max(nav, nav_date) as end_nav
    from {{ ref('int_nav_clean') }}
    group by code
),

periods as (
    select l.*, p.years, (l.end_date - to_years(p.years))::date as start_date
    from latest l
    cross join (values (1), (3), (5), (10)) p(years)
),

starts as (
    select p.*, n.nav_date as start_nav_date, n.nav as start_nav
    from periods p
    asof left join {{ ref('int_nav_clean') }} n
        on n.code = p.code and n.nav_date <= p.start_date
),

returns as (
    select code, end_date, end_nav, years,
           case when start_nav_date is not null and start_date - start_nav_date <= 7
                then pow(end_nav / start_nav, 1.0 / years) - 1 end as cagr
    from starts
)

select code, end_date as nav_date, end_nav as nav,
       max(cagr) filter (where years = 1) as return_1y,
       max(cagr) filter (where years = 3) as return_3y,
       max(cagr) filter (where years = 5) as return_5y,
       max(cagr) filter (where years = 10) as return_10y
from returns
group by all
