"""Capacity rows from ReEDS commit dfbc3a83.

Source: tests/data/test_Upgrader/outputs/cap_ivrt.csv
Commit: https://github.com/ReEDS-Model/ReEDS/commit/dfbc3a83ab77eb15ef09b39134f79e896d101df4
"""

import polars as pl
import pytest


@pytest.fixture
def legacy_reeds_capacity() -> pl.DataFrame:
    """Return class-suffixed renewable and classless storage capacity."""
    return pl.DataFrame(
        {
            "i": ["wind-ons_1", "wind-ons_2", "geohydro_allkm_7", "pumped-hydro"],
            "v": ["init-1", "init-1", "new1", "init-1"],
            "r": ["p9", "p9", "p10", "p3"],
            "t": [2032, 2032, 2032, 2032],
            "Value": [3.0, 60.0, 73.1, 314.0],
        }
    )
