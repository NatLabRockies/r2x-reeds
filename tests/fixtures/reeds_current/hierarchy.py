"""Hierarchy sample from ReEDS commit 71762d95.

Run: https://github.com/ReEDS-Model/ReEDS/actions/runs/46525123840
Commit: https://github.com/ReEDS-Model/ReEDS/commit/71762d95ec26acb9597f9e62958ca02682209d56
"""

import polars as pl
import pytest


@pytest.fixture
def current_reeds_hierarchy() -> pl.DataFrame:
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
