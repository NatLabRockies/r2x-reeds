"""Plant characteristic rows from ReEDS commit dfbc3a83.

Source: tests/data/test_Upgrader/inputs_case/plantcharout.csv
Commit: https://github.com/ReEDS-Model/ReEDS/commit/dfbc3a83ab77eb15ef09b39134f79e896d101df4
"""

import polars as pl
import pytest


@pytest.fixture
def legacy_reeds_plant_characteristics() -> pl.DataFrame:
    """Return geothermal and wind fixed O&M values across solve years."""
    return pl.DataFrame(
        {
            "*i": [
                "geohydro_allkm_1",
                "geohydro_allkm_7",
                "wind-ons_1",
                "geohydro_allkm_1",
                "geohydro_allkm_7",
            ],
            "t": [2032, 2032, 2032, 2029, 2029],
            "variable": ["fom"] * 5,
            "value": [66616.0, 105492.0, 18636.0, 66668.0, 109703.0],
        }
    )
