"""Whole-parser profile and reserve behavior with controlled real input files."""

import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import h5py
import numpy as np
import polars as pl
import pytest

from r2x_core import DataStore, PluginContext
from r2x_core.exceptions import PluginError, ReaderError
from r2x_reeds import ReEDSConfig, ReEDSParser
from r2x_reeds.models import ReEDSDemand, ReEDSGenerator, ReEDSReserve, ReEDSVariableGenerator
from r2x_reeds.models.enums import ReserveDirection, ReserveType
from tests.fixtures.data_fixtures import csv_file_mapping, current_data_store
from tests.test_resource_class_compatibility import write_report

pytestmark = [pytest.mark.integration, pytest.mark.polars]


def write_hourly_profile_file(
    path: Path,
    /,
    *,
    columns: list[str],
    values: np.ndarray,
    solve_year: int | None = None,
) -> None:
    """Write the existing named-index HDF5 format used by the real source readers."""
    timestamps = (
        (np.datetime64("2012-01-01") + np.arange(values.shape[0]) * np.timedelta64(1, "h"))
        .astype("datetime64[s]")
        .astype("S19")
    )
    with h5py.File(path, "w") as handle:
        handle.create_dataset("columns", data=np.asarray(columns, dtype="S32"))
        handle.create_dataset("data", data=values)
        if solve_year is None:
            handle.create_dataset("index_0", data=timestamps)
            handle.create_dataset("index_names", data=np.asarray(["datetime"], dtype="S8"))
        else:
            handle.create_dataset("index_0", data=np.full(values.shape[0], solve_year, dtype=np.int64))
            handle.create_dataset("index_1", data=timestamps)
            handle.create_dataset("index_names", data=np.asarray(["year", "datetime"], dtype="S8"))


@pytest.fixture
def wind_run(reeds_run_path: Path, tmp_path: Path) -> Path:
    run = tmp_path / "run"
    shutil.copytree(reeds_run_path, run, ignore=shutil.ignore_patterns("recf.h5", "plantcharout.csv"))
    (run / "inputs_case/plantcharout.csv").write_text("*i,c,t,variable,value\nwind-ons,0,2032,fom,100\n")
    write_hourly_profile_file(
        run / "inputs_case/recf.h5",
        columns=["wind-ons|1|p1", "wind-ons|2|p1"],
        values=np.asarray([[0.5, 0.8], [0.2, 0.4]]),
    )
    with h5py.File(run / "outputs/outputs.h5", "w") as handle:
        for group in ("cap_icvrt", "cap_deg_icvrt"):
            write_report(
                handle,
                group,
                i=["wind-ons"] * 3,
                c=["1", "2", "1"],
                v=["new1", "new1", "new2"],
                r=["p1"] * 3,
                t=[2032] * 3,
                Value=[10.0, 30.0, 20.0],
            )
        write_report(
            handle,
            "cf_adj_t",
            i=["wind-ons"] * 3,
            c=["1", "2", "1"],
            v=["new1", "new1", "new2"],
            t=[2032] * 3,
            Value=[0.8, 1.2, 1.1],
        )
    return run


@pytest.mark.parametrize("mode", ["standard", "degraded"])
def test_wind_adjustments_weight_vintages_within_each_class(
    wind_run: Path, mode: Literal["standard", "degraded"]
) -> None:
    config = ReEDSConfig(
        solve_year=2032, weather_year=2012, generator_capacity_source=mode, apply_cf_adjustment=True
    )
    ctx = PluginContext(config=config, store=DataStore(path=wind_run))
    system = ReEDSParser.from_context(ctx).run().system
    assert system is not None
    wind = {unit.resource_class: unit for unit in system.get_components(ReEDSVariableGenerator)}
    assert {key: unit.capacity for key, unit in wind.items()} == {"1": 30, "2": 30}
    np.testing.assert_allclose(system.get_time_series(wind["1"]).data, [15.0, 6.0])
    np.testing.assert_allclose(system.get_time_series(wind["2"]).data, [28.8, 14.4])


@pytest.mark.parametrize(
    ("mode", "expected_capacity", "expected_profile"),
    [
        ("standard", 60.0, [28.0, 11.2]),
        ("degraded", 80.0, [38.0, 15.2]),
    ],
)
def test_legacy_wind_outputs_preserve_classless_capacity_and_cf_adjustment(
    wind_run: Path,
    mode: Literal["standard", "degraded"],
    expected_capacity: float,
    expected_profile: list[float],
) -> None:
    with h5py.File(wind_run / "outputs/outputs.h5", "w") as handle:
        write_report(
            handle,
            "cap_ivrt",
            i=["wind-ons"] * 2,
            v=["new1", "new2"],
            r=["p1"] * 2,
            t=[2032] * 2,
            Value=[40.0, 20.0],
        )
        write_report(
            handle,
            "cap_deg_ivrt",
            i=["wind-ons"] * 2,
            v=["new1", "new2"],
            r=["p1"] * 2,
            t=[2032] * 2,
            Value=[50.0, 30.0],
        )
        write_report(
            handle,
            "cf_adj_t",
            i=["wind-ons"] * 2,
            v=["new1", "new2"],
            t=[2032] * 2,
            Value=[0.8, 1.2],
        )
    write_hourly_profile_file(
        wind_run / "inputs_case/recf.h5",
        columns=["wind-ons|p1"],
        values=np.asarray([[0.5], [0.2]]),
    )
    (wind_run / "inputs_case/plantcharout.csv").write_text(
        "*i,t,variable,value\nwind-ons,2032,fom,100\n",
        encoding="utf-8",
    )

    config = ReEDSConfig(
        solve_year=2032, weather_year=2012, generator_capacity_source=mode, apply_cf_adjustment=True
    )
    result = ReEDSParser.from_context(PluginContext(config=config, store=DataStore(path=wind_run))).run()

    assert result.system is not None
    wind = next(iter(result.system.get_components(ReEDSVariableGenerator)))
    assert wind.capacity == expected_capacity
    assert wind.resource_class == "0"
    np.testing.assert_allclose(result.system.get_time_series(wind).data, expected_profile)


@pytest.mark.parametrize(("mode", "group"), [("standard", "cap_icvrt"), ("degraded", "cap_deg_icvrt")])
def test_duplicate_capacity_key_cannot_inflate_wind_generation(
    wind_run: Path, mode: Literal["standard", "degraded"], group: str
) -> None:
    with h5py.File(wind_run / "outputs/outputs.h5", "r+") as handle:
        handle[f"{group}/v"][2] = b"NEW1"
    config = ReEDSConfig(solve_year=2032, weather_year=2012, generator_capacity_source=mode)
    ctx = PluginContext(config=config, store=DataStore(path=wind_run))
    with pytest.raises(PluginError, match="Duplicate generator capacity keys"):
        ReEDSParser.from_context(ctx).run()


@pytest.mark.parametrize(
    "wind_header",
    ["wind-ofs-fixed|1|p1", "wind-ofs-fixed|1|P1", "WIND-OFS-FIXED|1|P1"],
    ids=["exact", "region-case", "technology-and-region-case"],
)
def test_offshore_wind_profiles_and_reserves_match_case_insensitively(
    reeds_run_path: Path, tmp_path: Path, wind_header: str
) -> None:
    run_path = tmp_path / "run"
    shutil.copytree(reeds_run_path, run_path)
    inputs = run_path / "inputs_case"
    hierarchy_path = inputs / "hierarchy.csv"
    pl.read_csv(hierarchy_path).with_columns(
        pl.when(pl.col("*r") == "p1").then(pl.lit("controlled")).otherwise(pl.lit("rest")).alias("transreg")
    ).write_csv(hierarchy_path)
    (run_path / "outputs" / "cap_icvrt.csv").write_text(
        "i,c,v,r,t,Value\nwind-ofs-fixed,1,new1,p1,2032,100\n", encoding="utf-8"
    )
    with h5py.File(inputs / "load.h5", "r") as handle:
        load_columns = [value.decode() for value in handle["columns"][:]]
    write_hourly_profile_file(
        inputs / "load.h5",
        columns=load_columns,
        values=np.full((2, len(load_columns)), 10.0),
        solve_year=2032,
    )
    write_hourly_profile_file(
        inputs / "recf.h5",
        columns=[wind_header],
        values=np.asarray([[0.5], [0.25]]),
    )
    config = ReEDSConfig(solve_year=2032, weather_year=2012, case_name="wind-case-test")
    result = ReEDSParser.from_context(PluginContext(config=config, store=current_data_store(run_path))).run()

    assert result.system is not None
    system = result.system
    wind = next(
        generator
        for generator in system.get_components(ReEDSGenerator)
        if generator.technology == "wind-ofs-fixed"
    )
    np.testing.assert_allclose(system.get_time_series(wind, name="max_active_power").data, [50.0, 25.0])
    region = wind.region.transmission_region
    for reserve_type, expected in {
        "SPINNING": [0.3, 0.3],
        "FLEXIBILITY": [5.0, 2.5],
        "REGULATION": [2.6, 1.35],
    }.items():
        reserve = system.get_component(ReEDSReserve, f"{region}_{reserve_type}")
        requirement = system.get_time_series(reserve, name="requirement").data
        np.testing.assert_allclose(requirement[:2], expected)
        np.testing.assert_allclose(requirement[2:], 0.0)


@pytest.mark.parametrize(
    "headers",
    [
        ["wind-ofs-fixed|1|p1", "WIND-OFS-FIXED|1|P1"],
        ["wind-ß|1|p1", "wind-ss|1|p1"],
    ],
    ids=["ascii", "unicode-casefold"],
)
def test_renewable_profile_key_collisions_are_rejected(
    reeds_run_path: Path, tmp_path: Path, headers: list[str]
) -> None:
    run_path = tmp_path / "run"
    shutil.copytree(reeds_run_path, run_path)
    with h5py.File(run_path / "inputs_case" / "recf.h5", "w") as handle:
        string_dtype = h5py.string_dtype(encoding="utf-8")
        handle.create_dataset("columns", data=np.asarray(headers, dtype=string_dtype))
        handle.create_dataset("data", data=np.asarray([[0.5, 0.5]]))
        handle.create_dataset("index_0", data=np.asarray(["2013-01-01T00:00:00"], dtype="S19"))
        handle.create_dataset("index_names", data=np.asarray(["datetime"], dtype="S8"))

    config = ReEDSConfig(solve_year=2032, weather_year=2012, case_name="wind-collision-test")
    with pytest.raises(PluginError, match=r"renewable profile.*collid") as error:
        ReEDSParser.from_context(PluginContext(config=config, store=current_data_store(run_path))).run()
    assert all(header in str(error.value) for header in headers)


@pytest.mark.parametrize(
    ("exclude_solar", "profile_hours", "load_hours", "unprofiled_solar_capacity", "source_policy"),
    [
        (False, 8760, 8760, 0, "default"),
        (True, 8760, 8760, 0, "default"),
        (False, 8, 8760, 300, "default"),
        (False, 8, 8, 300, "default"),
        (False, 8760, 8760, 0, "market"),
        (False, 8760, 8760, 0, "empty-default"),
        (False, 8760, 8760, 0, "no-costs"),
        (False, 8760, 8760, 0, "no-percentages"),
        (False, 8760, 8760, 0, "malformed-default"),
    ],
    ids=[
        "both-providers",
        "solar-ineligible",
        "short-renewable-full-load-and-missing-contributor",
        "short-load-and-renewable-profiles-and-missing-contributor",
        "market-costs",
        "present-empty-default-does-not-select-market",
        "no-cost-source",
        "configured-percentage-metadata",
        "present-malformed-default-does-not-select-market",
    ],
)
def test_reserve_requirements_and_provider_membership_are_distinct_policies(
    reeds_run_path: Path,
    reeds_config: ReEDSConfig,
    tmp_path: Path,
    exclude_solar: bool,
    profile_hours: int,
    load_hours: int,
    unprofiled_solar_capacity: int,
    source_policy: str,
) -> None:
    """Activity-gated solar capacity affects requirements even when solar cannot provide reserve."""
    with TemporaryDirectory(prefix="reserve-profiles-", dir=tmp_path) as directory:
        run_path = Path(directory) / "run"
        shutil.copytree(reeds_run_path, run_path)
        inputs = run_path / "inputs_case"
        outputs = run_path / "outputs"
        hierarchy_path = inputs / "hierarchy.csv"
        hierarchy = pl.read_csv(hierarchy_path)
        hierarchy.with_columns(
            pl.when(pl.col("*r") == "p1")
            .then(pl.lit("controlled"))
            .otherwise(pl.lit("rest"))
            .alias("transreg")
        ).write_csv(hierarchy_path)
        (outputs / "cap_icvrt.csv").write_text(
            "i,c,v,r,t,Value\nwind-ons,1,new1,p1,2032,100\nupv,1,new1,p1,2032,200\n"
        )
        if unprofiled_solar_capacity:
            with (outputs / "cap_icvrt.csv").open("a") as output:
                output.write(f"upv,2,new1,p1,2032,{unprofiled_solar_capacity}\n")
        with h5py.File(inputs / "load.h5", "r") as handle:
            load_columns = [value.decode() for value in handle["columns"][:]]
        write_hourly_profile_file(
            inputs / "load.h5",
            columns=load_columns,
            values=np.full((load_hours, len(load_columns)), 10.0),
            solve_year=2032,
        )
        write_hourly_profile_file(
            inputs / "recf.h5",
            columns=["wind-ons|1|p1", "upv|1|p1"],
            values=np.tile([[0.2, 0.0], [0.0, 0.5]], (profile_hours // 2, 1)),
        )
        (inputs / "orperc.csv").write_text(",or_load,or_wind,or_pv\nSPINNING,0.9,0.8,0.7\n")
        default_costs = inputs / "cost_opres_default.csv"
        market_costs = inputs / "cost_opres_market.csv"
        default_costs.write_text(",reg,flex,spin\nfirst,1,3,5\nsecond,3,5,9\n")
        market_costs.write_text(",reg,flex,spin\nfirst,20,30,100\nsecond,40,50,200\n")
        if source_policy in {"market", "no-costs"}:
            default_costs.unlink()
        if source_policy == "empty-default":
            default_costs.write_text(",reg,flex,spin\n")
        if source_policy == "no-costs":
            market_costs.unlink()
        if source_policy == "no-percentages":
            (inputs / "orperc.csv").unlink()
        if source_policy == "malformed-default":
            default_costs.write_bytes(b"\xff\xfe")
        config_path = tmp_path / "reserve-config"
        shutil.copytree(reeds_config.config_path, config_path)
        defaults_path = config_path / "defaults.json"
        defaults = json.loads(defaults_path.read_text(encoding="utf-8"))
        product = next(item for item in defaults["reserve_products"] if item["reserve_type"] == "SPINNING")
        product.update(
            load_fraction=0.3,
            wind_fraction=0.1,
            solar_fraction=0.2,
            default_load_percentage=0.6,
            default_wind_percentage=0.5,
            default_solar_percentage=0.4,
        )
        defaults["reserve_products"] = [product]
        defaults["reserve_provider_exclusions"] = (
            [{"reserve_type": "SPINNING", "technology_category": "solar"}] if exclude_solar else []
        )
        defaults_path.write_text(json.dumps(defaults), encoding="utf-8")
        config = ReEDSConfig(
            solve_year=reeds_config.solve_year,
            weather_year=reeds_config.weather_year,
            case_name=reeds_config.case_name,
            scenario=reeds_config.scenario,
            config_path_override=config_path,
        )
        store = current_data_store(run_path, data_files=csv_file_mapping())
        context = PluginContext(config=config, store=store)

        if source_policy == "malformed-default":
            with pytest.raises(PluginError, match="reserve_costs_default") as raised:
                ReEDSParser.from_context(context).run()
            assert isinstance(raised.value.__cause__, ReaderError)
            assert isinstance(raised.value.__cause__.__cause__, ValueError)
            return
        result = ReEDSParser.from_context(context).run()

        assert result.system is not None
        system = result.system
        reserves = {reserve.name: reserve for reserve in system.get_components(ReEDSReserve)}
        assert set(reserves) == {"controlled_SPINNING", "rest_SPINNING"}
        controlled = reserves["controlled_SPINNING"]
        for reserve in reserves.values():
            assert reserve.reserve_type is ReserveType.SPINNING
            assert reserve.direction is ReserveDirection.UP
            expected_percentages = (0.6, 0.5, 0.4) if source_policy == "no-percentages" else (0.9, 0.8, 0.7)
            assert (reserve.or_load_percentage, reserve.or_wind_percentage, reserve.or_pv_percentage) == (
                expected_percentages
            )
            expected_cost: float | None = 7.0
            if source_policy in {"empty-default", "no-costs"}:
                expected_cost = None
            elif source_policy == "market":
                expected_cost = 150.0
            assert reserve.spin_cost == expected_cost
            assert reserve.reg_cost is None
            assert reserve.flex_cost is None
            assert reserve.duration == 3600
            assert reserve.time_frame == 300
            assert reserve.vors == 400000.0
        requirement = system.get_time_series(controlled, name="requirement")
        expected_requirement = np.zeros(8760)
        expected_requirement[:load_hours] = 3.0
        expected_requirement[:profile_hours] = np.tile(
            [5.0, 3.0 + (200.0 + unprofiled_solar_capacity) * 0.2], profile_hours // 2
        )
        np.testing.assert_allclose(requirement.data, expected_requirement)
        assert requirement.initial_timestamp == datetime(2012, 1, 1)
        assert requirement.resolution == timedelta(hours=1)
        assert requirement.length == 8760
        generators = {
            (generator.technology, generator.resource_class): generator
            for generator in system.get_components(ReEDSVariableGenerator)
        }
        expected_technologies = {("wind-ons", "1"), ("upv", "1")}
        if unprofiled_solar_capacity:
            expected_technologies.add(("upv", "2"))
            assert not system.has_time_series(generators[("upv", "2")])
        assert set(generators) == expected_technologies
        wind = generators[("wind-ons", "1")]
        solar = generators[("upv", "1")]
        np.testing.assert_allclose(
            system.get_time_series(wind).data, np.tile([20.0, 0.0], profile_hours // 2)
        )
        np.testing.assert_allclose(
            system.get_time_series(solar).data, np.tile([0.0, 100.0], profile_hours // 2)
        )
        assert wind.ext["reserves"] == [controlled.name]
        assert solar.ext.get("reserves", []) == ([] if exclude_solar else [controlled.name])
        demands = list(system.get_components(ReEDSDemand))
        assert len(demands) == len(load_columns)
        assert all(demand.max_active_power == 10.0 for demand in demands)
        for demand in demands:
            load_series = system.get_time_series(demand)
            assert load_series.length == load_hours
            np.testing.assert_allclose(load_series.data, np.full(load_hours, 10.0))
