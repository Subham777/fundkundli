select code, name, amc, asset_class, category, category_slug, plan, pair_code, slug, ter, aum_crore, first_nav_date
from {{ ref('stg_funds') }}
