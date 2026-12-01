"""Samples from ReEDS run 71762d95.

CI run: https://github.com/ReEDS-Model/ReEDS/actions/runs/46525123840
Commit: https://github.com/ReEDS-Model/ReEDS/commit/71762d95ec26acb9597f9e62958ca02682209d56
"""

from collections.abc import Callable, Mapping

import polars as pl
import pytest

from .hierarchy import frame as hierarchy_frame
from .hierarchy import reeds_71762d95_hierarchy as reeds_71762d95_hierarchy
from .load_profiles import frame as load_profiles_frame
from .load_profiles import reeds_71762d95_load_profiles as reeds_71762d95_load_profiles


@pytest.fixture(
    params=[
        pytest.param(
            {"hierarchy": hierarchy_frame, "load_profiles": load_profiles_frame},
            id="71762d95",
        )
    ]
)
def reeds_71762d95_sources(request) -> Mapping[str, Callable[[], pl.DataFrame]]:
    """Return input factories for this ReEDS run."""
    return request.param
