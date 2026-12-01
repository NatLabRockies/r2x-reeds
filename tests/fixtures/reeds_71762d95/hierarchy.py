"""Hierarchy sample from ReEDS run 71762d95."""

from collections.abc import Callable, Mapping

import polars as pl
import pytest


@pytest.fixture
def reeds_71762d95_hierarchy(
    reeds_71762d95_sources: Mapping[str, Callable[[], pl.DataFrame]],
) -> pl.DataFrame:
    """Return the hierarchy sample."""
    return reeds_71762d95_sources["hierarchy"]()


def frame() -> pl.DataFrame:
    """Return the CA_LA hierarchy row."""
    return pl.DataFrame(
        [
            {
                "*r": "CA_LA",
                "nercr": "WECC_CA",
                "transreg": "CAISO",
                "transgrp": "CAISO",
                "cendiv": "Pacific",
                "st": "CA",
                "interconnect": "western",
                "country": "USA",
                "usda_region": "pacific",
                "h2ptcreg": "California",
                "hurdlereg": "CAISO",
                "gasreg": "California",
                "ccreg": "CAISO",
            }
        ]
    )
