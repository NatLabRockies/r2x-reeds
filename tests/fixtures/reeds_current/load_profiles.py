"""Load profile sample from ReEDS commit 71762d95.

Run: https://github.com/ReEDS-Model/ReEDS/actions/runs/46525123840
Commit: https://github.com/ReEDS-Model/ReEDS/commit/71762d95ec26acb9597f9e62958ca02682209d56
"""

import polars as pl
import pytest


@pytest.fixture
def current_reeds_load_profiles() -> pl.DataFrame:
    """Return two decoded hourly load rows."""
    return pl.DataFrame(
        [
            {"year": 2030, "datetime": "2012-01-01T00:00:00", "CA_LA": 14061.46484375},
            {"year": 2030, "datetime": "2012-01-01T01:00:00", "CA_LA": 13551.966796875},
        ]
    )
