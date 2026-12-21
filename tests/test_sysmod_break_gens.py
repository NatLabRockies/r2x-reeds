from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from infrasys import SingleTimeSeries

from r2x_core import System
from r2x_reeds.models.components import (
    ReEDSEmission,
    ReEDSGenerator,
    ReEDSHydroGenerator,
    ReEDSRegion,
    ReEDSThermalGenerator,
)
from r2x_reeds.models.enums import EmissionType
from r2x_reeds.sysmod.break_gens import BreakGensConfig, break_generators
from r2x_reeds.sysmod.pcm_defaults import PCMDefaultsConfig, add_pcm_defaults

pytestmark = [pytest.mark.integration]


@pytest.fixture
def system_with_region(sample_region):
    system = System(name="Test", auto_add_composed_components=True)
    system.add_component(sample_region)
    return system, sample_region


def _run_break(system: System, **kwargs) -> System:
    result = break_generators(system, BreakGensConfig(**kwargs))
    assert result.is_ok()
    return result.unwrap()


def test_break_generator_fails_with_wrong_reference_type():
    sys = System(name="Test")

    result = break_generators(sys, BreakGensConfig(reference_units={"wind": "invalid"}))
    assert result.is_err()
    assert "No reference technologies" in str(result.unwrap_err())


def test_break_generator_fails_with_missing_file(tmp_path: Path):
    sys = System(name="Test")
    missing = tmp_path / "missing.json"

    result = break_generators(sys, BreakGensConfig(reference_units=missing))
    assert result.is_err()
    assert "Reference technologies file not found" in str(result.unwrap_err())
    assert isinstance(result.unwrap_err(), FileNotFoundError)


def test_break_generator_warns_on_duplicate_reference(tmp_path: Path, caplog):
    """Ensure duplicate entries in reference files log a warning but do not crash."""
    import json

    class DummySystem:
        def get_components(self, *_args, **_kwargs):
            return []

    sys = DummySystem()
    reference_path = tmp_path / "pcm_defaults.json"
    reference_path.write_text(
        json.dumps(
            [
                {"name": "battery", "capacity_MW": 10},
                {"name": "battery", "capacity_MW": 12},
                {"name": "wind", "capacity_MW": 50},
            ]
        )
    )

    result = break_generators(cast(Any, sys), BreakGensConfig(reference_units=reference_path))
    assert result.is_ok()

    assert "Duplicate entries found for key 'name'" in caplog.text


def test_break_generator_fails_with_malformed_json(tmp_path: Path):
    sys = System(name="Test")
    malformed = tmp_path / "malformed.json"
    malformed.write_text("{invalid", encoding="utf-8")

    result = break_generators(sys, BreakGensConfig(reference_units=malformed))

    assert result.is_err()
    assert isinstance(result.unwrap_err(), json.JSONDecodeError)


def test_break_generators_splits_and_preserves_data(system_with_region) -> None:
    """Test that break_generators correctly splits large generators while preserving data."""
    system, region = system_with_region
    original = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    system.add_component(original)

    emission = ReEDSEmission(rate=1.0, type=EmissionType.CO2)
    system.add_supplemental_attribute(original, emission)
    ts = SingleTimeSeries.from_array(
        data=[1.0, 2.0],
        name="max_active_power",
        initial_timestamp=datetime(2024, 1, 1),
        resolution=timedelta(hours=1),
    )
    system.add_time_series(ts, original)
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(system, reference_units=reference)

    generators = list(system.get_components(ReEDSGenerator))
    assert {gen.name for gen in generators} == {"gen_01", "gen_02", "gen_03"}
    assert sorted(gen.capacity for gen in generators) == [20.0, 50.0, 50.0]
    for gen in generators:
        assert gen.region is original.region
        assert gen.category == original.category
        assert gen.technology == original.technology
        assert system.has_time_series(gen)
        assert system.get_time_series(gen).data.tolist() == pytest.approx(
            [gen.capacity / 120.0, 2.0 * gen.capacity / 120.0]
        )
        attrs = system.get_supplemental_attributes_with_component(gen)
        assert len(attrs) == 1
        assert attrs[0].rate == pytest.approx(1.0)


def test_break_generators_preserves_multiple_time_series_and_features(system_with_region) -> None:
    system, region = system_with_region
    original = ReEDSHydroGenerator(
        name="gen", region=region, technology="hyded", capacity=142.0, category="hyded", is_dispatchable=True
    )
    system.add_component(original)
    series_specs = [
        ("max_active_power", 2030, [142.0, 71.0]),
        ("max_active_power", 2035, [3.0, 4.0]),
        ("hydro_budget", 2035, [5.0, 6.0]),
    ]
    for name, solve_year, values in series_specs:
        series = SingleTimeSeries.from_array(
            data=values,
            name=name,
            initial_timestamp=datetime(2024, 1, 1),
            resolution=timedelta(hours=1),
        )
        system.add_time_series(series, original, solve_year=solve_year, weather_year=2012)

    _run_break(system, reference_units={"hyded": {"capacity_MW": 50}})

    generators = list(system.get_components(ReEDSGenerator))
    assert {gen.name for gen in generators} == {"gen_01", "gen_02", "gen_03"}
    assert sorted(gen.capacity for gen in generators) == [42.0, 50.0, 50.0]
    for gen in generators:
        keys = system.list_time_series_keys(gen)
        assert len(keys) == len(series_specs)
        actual = {
            (key.name, key.features["solve_year"]): (
                key.features["weather_year"],
                system.get_time_series_by_key(gen, key).data.tolist(),
            )
            for key in keys
        }
        for name, solve_year, values in series_specs:
            weather_year, actual_values = actual[name, solve_year]
            assert weather_year == 2012
            scale = gen.capacity / 142.0 if name == "max_active_power" else 1.0
            assert actual_values == pytest.approx([value * scale for value in values])
    for name, solve_year, values in series_specs[:2]:
        total = sum(
            system.get_time_series(gen, name=name, solve_year=solve_year, weather_year=2012).data
            for gen in generators
        )
        assert total.tolist() == pytest.approx(values)


def test_break_generators_scales_profile_without_changing_shared_source(system_with_region) -> None:
    system, region = system_with_region
    original = ReEDSGenerator(name="gen", region=region, technology="wind", capacity=100.0, category="wind")
    other = ReEDSGenerator(name="other", region=region, technology="solar", capacity=100.0, category="solar")
    system.add_component(original)
    system.add_component(other)
    series = SingleTimeSeries.from_array(
        data=[100.0, 40.0],
        name="max_active_power",
        initial_timestamp=datetime(2024, 1, 1),
        resolution=timedelta(hours=1),
    )
    system.add_time_series(series, original, solve_year=2030)
    system.add_time_series(series, other, solve_year=2030)

    _run_break(system, reference_units={"wind": {"capacity_MW": 50}})

    shared = system.get_time_series_by_key(other, system.list_time_series_keys(other)[0])
    assert shared.data.tolist() == [100.0, 40.0]
    for name in ("gen_01", "gen_02"):
        child = system.get_component(ReEDSGenerator, name)
        key = system.list_time_series_keys(child)[0]
        profile = system.get_time_series_by_key(child, key)
        assert key.features == {"solve_year": 2030}
        assert profile.data.tolist() == pytest.approx([50.0, 20.0])
        assert profile.initial_timestamp == shared.initial_timestamp
        assert profile.resolution == shared.resolution


def test_break_generators_drops_small_remainder(system_with_region) -> None:
    """Test that generators below capacity_threshold are not split."""
    system, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=101.0,
        category="wind",
    )
    system.add_component(generator)
    series = SingleTimeSeries.from_array(
        data=[101.0, 50.5],
        name="max_active_power",
        initial_timestamp=datetime(2024, 1, 1),
        resolution=timedelta(hours=1),
    )
    system.add_time_series(series, generator)
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(system, reference_units=reference)

    generators = list(system.get_components(ReEDSGenerator))
    assert {gen.name for gen in generators} == {"gen_01", "gen_02"}
    assert sorted(gen.capacity for gen in generators) == [50.0, 50.0]
    assert sum(system.get_time_series(gen).data for gen in generators).tolist() == pytest.approx(
        [100.0, 50.0]
    )


@pytest.mark.parametrize("hydro", [False, True], ids=["thermal", "hydro"])
@pytest.mark.parametrize("pcm_first", [False, True], ids=["split-then-pcm", "pcm-then-split"])
def test_break_generators_preserves_fractional_ramp_defaults(system_with_region, hydro, pcm_first):
    system, region = system_with_region
    if hydro:
        original = ReEDSHydroGenerator(
            name="gen",
            region=region,
            technology="hyded",
            category="hyded",
            capacity=700.0,
            is_dispatchable=True,
        )
    else:
        original = ReEDSThermalGenerator(
            name="gen",
            region=region,
            technology="gas-cc",
            category="gas-cc",
            capacity=700.0,
            heat_rate=9.0,
            fuel_type="gas",
        )
    system.add_component(original)
    config = PCMDefaultsConfig(pcm_defaults_dict={original.technology: {"ramp_rate": 0.05}})
    if pcm_first:
        add_pcm_defaults(system, config).unwrap()
    _run_break(system, reference_units={original.technology: {"capacity_MW": 320.0}})
    if not pcm_first:
        add_pcm_defaults(system, config).unwrap()

    generators = list(system.get_components(type(original)))
    assert sorted(generator.capacity for generator in generators) == [60.0, 320.0, 320.0]
    assert all(generator.ramp_rate == pytest.approx(0.05) for generator in generators)


def test_break_generators_respects_non_break_list(system_with_region) -> None:
    """Test that generators in non_break_techs list are not split."""
    system, region = system_with_region
    original = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    system.add_component(original)
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(system, reference_units=reference, skip_categories=["wind"])

    generators = list(system.get_components(ReEDSGenerator))
    assert generators == [original]


def test_break_gens_uses_reference_dict(system_with_region) -> None:
    """Test that break_generators works with reference dict parameter."""
    system, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="pv",
        capacity=95.0,
        category="solar",
    )
    system.add_component(generator)
    reference = {"solar": {"capacity_MW": 40}}

    _run_break(system, reference_units=reference)

    generators = list(system.get_components(ReEDSGenerator))
    assert {gen.name for gen in generators} == {"gen_01", "gen_02", "gen_03"}
    assert sorted(gen.capacity for gen in generators) == [15.0, 40.0, 40.0]


def test_break_gens_reads_file(tmp_path: Path, system_with_region) -> None:
    """Test that break_generators can read reference data from file."""
    reference_path = tmp_path / "pcm_defaults.json"
    reference_path.write_text(json.dumps([{"name": "wind", "capacity_MW": 30}]))
    system, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=70.0,
        category="wind",
    )
    system.add_component(generator)

    _run_break(system, reference_units=reference_path)

    generators = list(system.get_components(ReEDSGenerator))
    assert sorted(gen.capacity for gen in generators) == [10.0, 30.0, 30.0]


def test_break_generators_skips_missing_category(system_with_region) -> None:
    """Test that generators with missing category are skipped."""
    system, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category=None,
    )
    system.add_component(generator)
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(system, reference_units=reference)

    assert list(system.get_components(ReEDSGenerator)) == [generator]


def test_break_generators_missing_reference(system_with_region) -> None:
    """Test that break_generators handles missing reference data gracefully."""
    system, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    system.add_component(generator)
    reference = {"solar": {"capacity_MW": 50}}

    _run_break(system, reference_units=reference)

    assert list(system.get_components(ReEDSGenerator)) == [generator]


def test_break_generators_missing_avg_capacity(system_with_region, caplog) -> None:
    """Test that break_generators handles missing avg_capacity in reference."""
    system, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    system.add_component(generator)
    reference = {"wind": {}}

    _run_break(system, reference_units=reference)

    assert list(system.get_components(ReEDSGenerator)) == [generator]
    assert "`capacity_MW` not found on reference_tech" in caplog.text


def test_break_generators_small_capacity_not_split(system_with_region) -> None:
    """Test that small capacity generators below threshold are not split."""
    system, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=40.0,
        category="wind",
    )
    system.add_component(generator)
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(system, reference_units=reference)

    assert list(system.get_components(ReEDSGenerator)) == [generator]


@pytest.mark.slow
def test_break_generators_respects_drop_threshold(system_with_region) -> None:
    """Ensure remainder above/below threshold controls final split count."""
    system, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=132.0,
        category="wind",
    )
    system.add_component(generator)
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(system, reference_units=reference, drop_capacity_threshold=40)

    generators = list(system.get_components(ReEDSGenerator))
    assert len(generators) == 2
    assert sorted(gen.capacity for gen in generators) == [50.0, 50.0]


def test_load_reference_units(caplog):
    from r2x_reeds.sysmod.break_gens import _load_reference_units

    _load_reference_units(reference_units=None)

    assert "No reference_units provided." in caplog.text


def test_normalize_reference_data_skips_invalid_records(caplog) -> None:
    """Ensure invalid reference records are skipped with warnings."""
    from r2x_reeds.sysmod.break_gens import _normalize_reference_data

    caplog.set_level("WARNING")
    result = _normalize_reference_data({"wind": "bad"}, "name", "<source>")
    assert result.is_err()
    assert "Skipping non-dict reference record" in caplog.text
    assert "No reference technologies" in str(result.unwrap_err())


def test_normalize_reference_data_missing_keys(caplog) -> None:
    """Ensure entries missing dedup key are skipped and reported."""
    from r2x_reeds.sysmod.break_gens import _normalize_reference_data

    caplog.set_level("WARNING")
    data = [{"capacity_MW": 50}, {"name": None}]
    result = _normalize_reference_data(data, "name", "<source>")
    assert result.is_err()
    assert "Skipping reference record missing key 'name'" in caplog.text


def test_normalize_reference_data_invalid_type() -> None:
    """Ensure invalid reference data types raise TypeError."""
    from r2x_reeds.sysmod.break_gens import _normalize_reference_data

    result = _normalize_reference_data("string", "name", "<source>")
    assert result.is_err()
    assert isinstance(result.unwrap_err(), TypeError)


def test_break_generators_return_same_type(system_with_region: tuple[System, Any], caplog) -> None:
    from r2x_reeds.models import ReEDSThermalGenerator

    sys, _ = system_with_region

    gen = ReEDSThermalGenerator.example()

    sys.add_component(gen)

    reference = {"thermal": {"capacity_MW": 50}}

    _run_break(sys, reference_units=reference, drop_capacity_threshold=40)

    assert len(list(sys.get_components(ReEDSThermalGenerator))) == 2
    assert next(iter(sys.get_components(ReEDSThermalGenerator))).capacity == 50


@pytest.mark.parametrize("technology", ["egs_allkm", "egs_nearfield", "geohydro_allkm"])
def test_break_generators_uses_collapsed_geothermal_reference_sizes(system_with_region, technology):
    system, region = system_with_region
    system.add_component(
        ReEDSGenerator(
            name="geo", region=region, technology=technology, category="geothermal", capacity=100.0
        )
    )

    _run_break(system, break_category="technology")

    assert [unit.capacity for unit in system.get_components(ReEDSGenerator)] == [50.0, 50.0]


def test_break_generators_with_default_reference_units(system_with_region) -> None:
    """Test that break_generators uses default reference units when none provided."""
    sys, region = system_with_region
    # Use a tech from the default pcm_defaults.json (if it exists)
    # We'll test the code path without specifying reference_units
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=100.0,
        category="notindefaults",
    )
    sys.add_component(generator)

    # Should not crash, just skip the generator
    _run_break(sys, reference_units=None)
    assert list(sys.get_components(ReEDSGenerator)) == [generator]


def test_create_split_generator_preserves_all_fields(system_with_region) -> None:
    """Test that _create_split_generator preserves all original generator fields."""
    from r2x_reeds.sysmod.break_gens import _create_split_generator

    sys, region = system_with_region
    original = ReEDSGenerator(
        name="original",
        region=region,
        technology="wind",
        capacity=100.0,
        category="wind",
        heat_rate=7.5,
        forced_outage_rate=0.05,
        planned_outage_rate=0.10,
        fuel_type="wind",
        fuel_price=0.1,
        vom_cost=25.0,
        vintage="2020",
    )

    split = _create_split_generator(sys, original, "split_01", 50.0)

    assert split.name == "split_01"
    assert split.capacity == 50.0
    assert split.region is original.region
    assert split.technology == original.technology
    assert split.category == original.category
    assert split.heat_rate == pytest.approx(7.5)
    assert split.forced_outage_rate == pytest.approx(0.05)
    assert split.planned_outage_rate == pytest.approx(0.10)
    assert split.fuel_type == "wind"
    assert split.fuel_price == pytest.approx(0.1)
    assert split.vom_cost == pytest.approx(25.0)
    assert split.vintage == "2020"


def test_create_split_generator_added_to_system(system_with_region) -> None:
    """Test that _create_split_generator adds component to system."""
    from r2x_reeds.sysmod.break_gens import _create_split_generator

    sys, region = system_with_region
    original = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=100.0,
        category="wind",
    )

    split = _create_split_generator(sys, original, "gen_01", 50.0)

    components = list(sys.get_components(ReEDSGenerator))
    assert split in components
    assert split.name in {c.name for c in components}


def test_break_system_generators_no_matching_components(system_with_region) -> None:
    """Test _break_system_generators when no generators match the break_category."""
    from r2x_reeds.sysmod.break_gens import _break_system_generators

    sys, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=100.0,
        category="wind",
    )
    sys.add_component(generator)
    reference = {"solar": {"capacity_MW": 50}}

    _break_system_generators(sys, reference, capacity_threshold=5, skip_categories=None)

    generators = list(sys.get_components(ReEDSGenerator))
    assert generators == [generator]


def test_break_system_generators_empty_skip_categories(system_with_region) -> None:
    """Test that empty skip_categories list is handled correctly."""
    from r2x_reeds.sysmod.break_gens import _break_system_generators

    sys, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    sys.add_component(generator)
    reference = {"wind": {"capacity_MW": 50}}

    _break_system_generators(sys, reference, capacity_threshold=5, skip_categories=[])

    generators = list(sys.get_components(ReEDSGenerator))
    assert len(generators) == 3
    assert {gen.name for gen in generators} == {"gen_01", "gen_02", "gen_03"}


def test_break_generators_capacity_exactly_matches_reference(system_with_region) -> None:
    """Test generator with capacity equal to reference capacity is not split."""
    sys, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=50.0,
        category="wind",
    )
    sys.add_component(generator)
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(sys, reference_units=reference)

    generators = list(sys.get_components(ReEDSGenerator))
    assert generators == [generator]


def test_break_generators_with_remainder_above_threshold(system_with_region) -> None:
    """Test that remainder strictly above threshold is created as separate generator."""
    sys, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=156.0,
        category="wind",
    )
    sys.add_component(generator)
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(sys, reference_units=reference, drop_capacity_threshold=5)

    generators = list(sys.get_components(ReEDSGenerator))
    # 156 / 50 = 3 splits with 6 MW remainder, remainder > 5 so it's included
    assert {gen.name for gen in generators} == {"gen_01", "gen_02", "gen_03", "gen_04"}
    assert sorted(gen.capacity for gen in generators) == [6.0, 50.0, 50.0, 50.0]


def test_break_generators_multiple_generators_in_system(system_with_region) -> None:
    """Test breaking multiple generators with mixed matching categories."""
    sys, region = system_with_region
    wind_gen = ReEDSGenerator(
        name="wind",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    solar_gen = ReEDSGenerator(
        name="solar",
        region=region,
        technology="pv",
        capacity=100.0,
        category="solar",
    )
    sys.add_component(wind_gen)
    sys.add_component(solar_gen)

    reference = {"wind": {"capacity_MW": 50}}

    _run_break(sys, reference_units=reference)

    generators = list(sys.get_components(ReEDSGenerator))
    names = {gen.name for gen in generators}
    assert "wind_01" in names
    assert "wind_02" in names
    assert "wind_03" in names
    assert "solar" in names  # Not broken


def test_break_generators_with_custom_break_category(system_with_region) -> None:
    """Test break_generators with custom break_category parameter."""
    sys, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="not_used",
    )
    sys.add_component(generator)

    # Use technology as the break category
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(sys, reference_units=reference, break_category="technology")

    generators = list(sys.get_components(ReEDSGenerator))
    assert {gen.name for gen in generators} == {"gen_01", "gen_02", "gen_03"}


def test_break_generators_include_regions_filter() -> None:
    """Only generators in selected balancing areas are disaggregated."""
    sys = System(name="Test", auto_add_composed_components=True)
    r1 = ReEDSRegion(name="p1")
    r2 = ReEDSRegion(name="p2")
    sys.add_component(r1)
    sys.add_component(r2)

    gen_r1 = ReEDSGenerator(
        name="gen_p1",
        region=r1,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    gen_r2 = ReEDSGenerator(
        name="gen_p2",
        region=r2,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    sys.add_component(gen_r1)
    sys.add_component(gen_r2)

    _run_break(
        sys,
        reference_units={"wind": {"capacity_MW": 50}},
        include_regions=["p1"],
    )

    names = {gen.name for gen in sys.get_components(ReEDSGenerator)}
    assert names == {"gen_p1_01", "gen_p1_02", "gen_p1_03", "gen_p2"}


def test_break_generators_include_generators_filter(system_with_region) -> None:
    """Only explicitly selected generators are disaggregated."""
    sys, region = system_with_region
    selected = ReEDSGenerator(
        name="selected_gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    untouched = ReEDSGenerator(
        name="untouched_gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    sys.add_component(selected)
    sys.add_component(untouched)

    _run_break(
        sys,
        reference_units={"wind": {"capacity_MW": 50}},
        include_generators=["selected_gen"],
    )

    names = {gen.name for gen in sys.get_components(ReEDSGenerator)}
    assert names == {"selected_gen_01", "selected_gen_02", "selected_gen_03", "untouched_gen"}


def test_break_generators_include_technologies_filter(system_with_region) -> None:
    """Only selected technologies are disaggregated."""
    sys, region = system_with_region
    wind = ReEDSGenerator(
        name="wind_gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    solar = ReEDSGenerator(
        name="solar_gen",
        region=region,
        technology="pv",
        capacity=120.0,
        category="solar",
    )
    sys.add_component(wind)
    sys.add_component(solar)

    _run_break(
        sys,
        reference_units={"wind": {"capacity_MW": 50}, "solar": {"capacity_MW": 50}},
        include_technologies=["wind"],
    )

    names = {gen.name for gen in sys.get_components(ReEDSGenerator)}
    assert names == {"wind_gen_01", "wind_gen_02", "wind_gen_03", "solar_gen"}


def test_break_generators_include_filters_use_or_behavior() -> None:
    """A generator should be split when it matches any include filter."""
    sys = System(name="Test", auto_add_composed_components=True)
    r1 = ReEDSRegion(name="p1")
    r2 = ReEDSRegion(name="p2")
    sys.add_component(r1)
    sys.add_component(r2)

    region_match_only = ReEDSGenerator(
        name="region_match",
        region=r1,
        technology="coal",
        capacity=120.0,
        category="coal",
    )
    generator_match_only = ReEDSGenerator(
        name="target_gen",
        region=r2,
        technology="coal",
        capacity=120.0,
        category="coal",
    )
    technology_match_only = ReEDSGenerator(
        name="tech_match",
        region=r2,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    no_match = ReEDSGenerator(
        name="no_match",
        region=r2,
        technology="solar",
        capacity=120.0,
        category="solar",
    )

    sys.add_component(region_match_only)
    sys.add_component(generator_match_only)
    sys.add_component(technology_match_only)
    sys.add_component(no_match)

    _run_break(
        sys,
        reference_units={
            "coal": {"capacity_MW": 50},
            "wind": {"capacity_MW": 50},
            "solar": {"capacity_MW": 50},
        },
        include_regions=["p1"],
        include_generators=["target_gen"],
        include_technologies=["wind"],
    )

    names = {gen.name for gen in sys.get_components(ReEDSGenerator)}
    assert names == {
        "region_match_01",
        "region_match_02",
        "region_match_03",
        "target_gen_01",
        "target_gen_02",
        "target_gen_03",
        "tech_match_01",
        "tech_match_02",
        "tech_match_03",
        "no_match",
    }


def test_load_reference_units_with_dict_input(caplog) -> None:
    """Test _load_reference_units with dict input."""
    from r2x_reeds.sysmod.break_gens import _load_reference_units

    reference = {"wind": {"capacity_MW": 50}, "solar": {"capacity_MW": 30}}

    result = _load_reference_units(reference)

    assert result.is_ok()
    data = result.unwrap()
    assert data == {
        "wind": {"capacity_MW": 50, "name": "wind"},
        "solar": {"capacity_MW": 30, "name": "solar"},
    }


def test_load_reference_units_dict_with_non_dict_values(caplog) -> None:
    """Test _load_reference_units when dict has non-dict values."""
    from r2x_reeds.sysmod.break_gens import _load_reference_units

    caplog.set_level("WARNING")
    reference = {"wind": "invalid"}

    result = _load_reference_units(reference)

    assert result.is_err()
    assert "Skipping non-dict reference record" in caplog.text


def test_normalize_reference_data_empty_list() -> None:
    """Test _normalize_reference_data with empty list."""
    from r2x_reeds.sysmod.break_gens import _normalize_reference_data

    result = _normalize_reference_data([], "name", "<source>")

    assert result.is_err()
    assert "No reference technologies" in str(result.unwrap_err())


def test_normalize_reference_data_with_dict_input_empty() -> None:
    """Test _normalize_reference_data with empty dict."""
    from r2x_reeds.sysmod.break_gens import _normalize_reference_data

    result = _normalize_reference_data({}, "name", "<source>")

    assert result.is_err()
    assert "No reference technologies" in str(result.unwrap_err())


def test_break_generators_preserves_other_attributes(system_with_region) -> None:
    """Test that breaking preserves supplemental attributes on all splits."""
    from r2x_reeds.models import ReEDSEmission
    from r2x_reeds.models.enums import EmissionType

    sys, region = system_with_region
    original = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=100.0,
        category="wind",
    )
    sys.add_component(original)

    # Add multiple supplemental attributes
    emission1 = ReEDSEmission(rate=2.0, type=EmissionType.CO2)
    emission2 = ReEDSEmission(rate=0.5, type=EmissionType.NOX)
    sys.add_supplemental_attribute(original, emission1)
    sys.add_supplemental_attribute(original, emission2)

    reference = {"wind": {"capacity_MW": 50}}

    _run_break(sys, reference_units=reference)

    generators = list(sys.get_components(ReEDSGenerator))
    for gen in generators:
        attrs = sys.get_supplemental_attributes_with_component(gen)
        assert len(attrs) == 2


def test_create_split_generator_with_none_values(system_with_region) -> None:
    """Test _create_split_generator preserves None values from original."""
    from r2x_reeds.sysmod.break_gens import _create_split_generator

    sys, region = system_with_region
    original = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=100.0,
        category=None,
        heat_rate=None,
        fuel_type=None,
    )

    split = _create_split_generator(sys, original, "split_01", 50.0)

    assert split.category is None
    assert split.heat_rate is None
    assert split.fuel_type is None


def test_break_generators_very_large_capacity(system_with_region) -> None:
    """Test breaking very large capacity generator."""
    sys, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=1000.0,
        category="wind",
    )
    sys.add_component(generator)
    reference = {"wind": {"capacity_MW": 100}}

    _run_break(sys, reference_units=reference)

    generators = list(sys.get_components(ReEDSGenerator))
    assert len(generators) == 10
    assert all(gen.capacity == 100.0 for gen in generators)


def test_break_generators_fractional_splits(system_with_region) -> None:
    """Test generator split results in expected fractional capacities."""
    sys, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=175.5,
        category="wind",
    )
    sys.add_component(generator)
    reference = {"wind": {"capacity_MW": 50}}

    _run_break(sys, reference_units=reference, drop_capacity_threshold=5)

    generators = list(sys.get_components(ReEDSGenerator))
    capacities = sorted(gen.capacity for gen in generators)
    assert capacities == [25.5, 50.0, 50.0, 50.0]


def test_normalize_reference_data_list_with_mixed_types(caplog) -> None:
    """Test _normalize_reference_data with list containing mixed types."""
    from r2x_reeds.sysmod.break_gens import _normalize_reference_data

    caplog.set_level("WARNING")
    data = [
        {"name": "wind", "capacity_MW": 50},
        "invalid_string",
        {"name": "solar", "capacity_MW": 30},
    ]

    result = _normalize_reference_data(data, "name", "<source>")

    assert result.is_ok()
    assert len(result.unwrap()) == 2
    # The warning comes from _deduplicate_records in utils.py
    assert "Skipping non-dict record during deduplication" in caplog.text


def test_load_reference_units_from_json_file(tmp_path: Path) -> None:
    """Test _load_reference_units loads from JSON file correctly."""
    from r2x_reeds.sysmod.break_gens import _load_reference_units

    ref_file = tmp_path / "ref.json"
    ref_data = {"wind": {"capacity_MW": 100}, "solar": {"capacity_MW": 50}}
    ref_file.write_text(json.dumps(ref_data))

    result = _load_reference_units(ref_file)

    assert result.is_ok()
    data = result.unwrap()
    assert "wind" in data
    assert data["wind"]["capacity_MW"] == 100


def test_break_generators_with_path_string_reference(tmp_path: Path, system_with_region) -> None:
    """Test break_generators with reference as string path."""
    sys, region = system_with_region
    generator = ReEDSGenerator(
        name="gen",
        region=region,
        technology="wind",
        capacity=120.0,
        category="wind",
    )
    sys.add_component(generator)

    ref_file = tmp_path / "ref.json"
    ref_data = {"wind": {"capacity_MW": 50}}
    ref_file.write_text(json.dumps(ref_data))

    _run_break(sys, reference_units=str(ref_file))

    generators = list(sys.get_components(ReEDSGenerator))
    assert {gen.name for gen in generators} == {"gen_01", "gen_02", "gen_03"}


def test_normalize_reference_data_dict_preserves_keys(caplog) -> None:
    """Test _normalize_reference_data preserves top-level dict keys as name."""
    from r2x_reeds.sysmod.break_gens import _normalize_reference_data

    data = {
        "wind": {"capacity_MW": 100},
        "solar": {"capacity_MW": 50},
    }

    result = _normalize_reference_data(data, "name", "<source>")

    assert result.is_ok()
    normalized = result.unwrap()
    assert normalized["wind"]["name"] == "wind"
    assert normalized["solar"]["name"] == "solar"


def test_normalize_reference_data_dict_with_existing_name(caplog) -> None:
    """Test _normalize_reference_data with existing name field in dict."""
    from r2x_reeds.sysmod.break_gens import _normalize_reference_data

    data = {
        "wind": {"name": "wind_custom", "capacity_MW": 100},
    }

    result = _normalize_reference_data(data, "name", "<source>")

    assert result.is_ok()
    normalized = result.unwrap()
    # The key in the result will be the name field value
    assert "wind_custom" in normalized
    assert normalized["wind_custom"]["name"] == "wind_custom"
