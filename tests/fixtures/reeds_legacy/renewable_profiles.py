"""Renewable profile rows from ReEDS commit dfbc3a83.

Source: tests/data/test_Upgrader/inputs_case/recf.h5
Commit: https://github.com/ReEDS-Model/ReEDS/commit/dfbc3a83ab77eb15ef09b39134f79e896d101df4
"""

from datetime import datetime

import polars as pl
import pytest


@pytest.fixture
def legacy_reeds_renewable_profiles() -> pl.DataFrame:
    """Return two hourly samples for two wind classes and distributed PV."""
    return pl.DataFrame(
        {
            "datetime": [datetime(2007, 1, 1), datetime(2007, 1, 1, 1)],
            "wind-ons_1|p9": [0.0804, 0.0895],
            "wind-ons_2|p9": [0.1562, 0.165],
            "distpv|p9": [0.0, 0.0],
        }
    )
