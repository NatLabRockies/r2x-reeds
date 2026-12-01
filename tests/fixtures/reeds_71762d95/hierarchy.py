"""Hierarchy sample from ReEDS run 71762d95."""

import polars as pl
import pytest


@pytest.fixture
def reeds_71762d95_hierarchy() -> pl.DataFrame:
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
