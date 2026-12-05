-- Each scheme sold as both a direct and a regular plan: what the regular plan's commission costs a year, in fees
-- and in returns.
select d.code as direct_code, r.code as regular_code, d.name as direct_name, d.category,
       r.ter - d.ter as ter_gap,
       dr.return_1y - rr.return_1y as return_gap_1y,
       dr.return_5y - rr.return_5y as return_gap_5y
from {{ ref('dim_fund') }} d
join {{ ref('dim_fund') }} r on r.code = d.pair_code
join {{ ref('fct_fund_returns') }} dr on dr.code = d.code
join {{ ref('fct_fund_returns') }} rr on rr.code = r.code
where d.plan = 'Direct' and r.plan = 'Regular'
