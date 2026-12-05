-- Every fund on the site has a NAV history, so a row in fct_fund_returns.
select f.code from {{ ref('dim_fund') }} f
anti join {{ ref('fct_fund_returns') }} r using (code)
