"""Load profile sample from ReEDS run 71762d95."""

from collections.abc import Callable, Mapping

import polars as pl
import pytest


@pytest.fixture
def reeds_71762d95_load_profiles(
    reeds_71762d95_sources: Mapping[str, Callable[[], pl.DataFrame]],
) -> pl.DataFrame:
    """Return the load profile sample."""
    return reeds_71762d95_sources["load_profiles"]()


def frame() -> pl.DataFrame:
    """Return two decoded hourly load rows."""
    return pl.DataFrame(
        [
            {"year": 2030, "datetime": "2012-01-01T00:00:00", "CA_LA": 14061.46484375},
            {"year": 2030, "datetime": "2012-01-01T01:00:00", "CA_LA": 13551.966796875},
        ]
    )
