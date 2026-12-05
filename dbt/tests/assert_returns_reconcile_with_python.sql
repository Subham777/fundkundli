-- Two independent implementations must agree: the trailing returns computed here in SQL and the ones the Python
-- pipeline computed (pipeline/series.py) for the site. A fund fails if one side has a return the other doesn't,
-- or if they differ by more than a hundred-thousandth of a percentage point.
with joined as (
    select f.code, f.name, p.years, p.py, p.sql
    from {{ ref('stg_funds') }} f
    join {{ ref('fct_fund_returns') }} r using (code)
    cross join lateral (values
        (1, f.py_return_1y, r.return_1y), (3, f.py_return_3y, r.return_3y),
        (5, f.py_return_5y, r.return_5y), (10, f.py_return_10y, r.return_10y)) p(years, py, sql)
)
select * from joined
where (py is null) != (sql is null) or abs(py - sql) > 1e-7
