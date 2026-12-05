-- Apply the Python pipeline's corrections in SQL:
--   * drop one-day spikes;
--   * every NAV before a k-for-1 split is divided by k, and before a 1-for-k consolidation multiplied by k, so a
--     NAV is scaled by the product of the factors of every event after its date.
with factors as (
    select code, nav_date,
           case kind when 'split' then 1.0 / factor else factor * 1.0 end as factor
    from {{ ref('stg_adjustments') }}
    where kind in ('split', 'consolidation')
),

spikes as (
    select code, nav_date from {{ ref('stg_adjustments') }} where kind = 'spike'
),

kept as (   -- the stored history also keeps funds outside tonight's list; only the site's funds go on
    select n.*
    from {{ ref('stg_nav') }} n
    semi join {{ ref('stg_funds') }} f on f.code = n.code
    anti join spikes s on s.code = n.code and s.nav_date = n.nav_date
),

scaled as (
    select k.code, k.nav_date, k.nav, product(f.factor) as factor
    from kept k
    left join factors f on f.code = k.code and f.nav_date > k.nav_date
    group by all
)

select code, nav_date, nav * coalesce(factor, 1.0) as nav, nav as nav_as_published
from scaled
