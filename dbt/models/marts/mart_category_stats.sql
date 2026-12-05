-- One row per category and plan type: how many funds, and their typical returns, costs and size. Sizes are per
-- scheme (direct and regular plans together), so they are summarised by the median, never summed across plans.
select f.category, f.asset_class, f.category_slug, coalesce(f.plan, 'Single plan') as plan,
       count(*) as funds,
       median(r.return_1y) as median_return_1y,
       median(r.return_3y) as median_return_3y,
       median(r.return_5y) as median_return_5y,
       median(r.return_10y) as median_return_10y,
       median(f.ter) as median_ter,
       median(f.aum_crore) as median_aum_crore
from {{ ref('dim_fund') }} f
join {{ ref('fct_fund_returns') }} r using (code)
group by all
