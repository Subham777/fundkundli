select code, nav_date, kind, factor
from {{ source('pipeline', 'adjustments') }}
