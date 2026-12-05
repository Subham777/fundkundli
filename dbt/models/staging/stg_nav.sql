select code, d as nav_date, nav
from {{ source('pipeline', 'nav') }}
