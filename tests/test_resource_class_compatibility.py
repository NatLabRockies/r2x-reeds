"""ReEDS resource-class input contracts."""

import shutil
from datetime import datetime
from pathlib import Path

import h5py
import numpy as np
import polars as pl
import pytest

from r2x_core import DataReader, DataStore, PluginContext, PluginError, System, TabularSource, assemble_tables
from r2x_core.exceptions import ReaderError
from r2x_core.polars_adapter import PolarsTabularBackend
from r2x_reeds import ReEDSConfig, ReEDSParser
from r2x_reeds.models import ReEDSRegion, ReEDSVariableGenerator
from r2x_reeds.sysmod.pcm_defaults import PCMDefaultsConfig, add_pcm_defaults


@pytest.mark.parametrize(
    ("source_name", "group_name"),
    [("online_capacity", "cap_icvrt"), ("online_capacity_degraded", "cap_deg_icvrt")],
)
def test_capacity_reports_preserve_resource_classes(
    tmp_path: Path, source_name: str, group_name: str
) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    with h5py.File(outputs / "outputs.h5", "w") as handle:
        group = handle.create_group(group_name)
        for name, values in {
            "columns": ["i", "c", "v", "r", "t", "Value"],
            "i": ["wind-ons", "wind-ons"],
            "c": ["1", "2"],
            "v": ["new1", "new1"],
            "r": ["p1", "p1"],
        }.items():
            group.create_dataset(name, data=np.asarray(values, dtype="S16"))
        group.create_dataset("t", data=[2030, 2030])
        group.create_dataset("Value", data=[10.0, 30.0])

    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")
    sources = DataReader().read_data_files([store[source_name]], folder_path=tmp_path)
    source = sources[source_name]
    assert isinstance(source, TabularSource)
    assert source.data.collect().select("technology", "resource_class", "capacity").rows() == [
        ("wind-ons", "1", 10.0),
        ("wind-ons", "2", 30.0),
    ]


def test_pumped_storage_reference_reads_class_indexed_power(tmp_path: Path) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    with h5py.File(outputs / "outputs.h5", "w") as handle:
        group = handle.create_group("cap_icvrt")
        for name, values in {
            "columns": ["i", "c", "v", "r", "t", "Value"],
            "i": ["pumped-hydro"],
            "c": ["0"],
            "v": ["init-1"],
            "r": ["p1"],
        }.items():
            group.create_dataset(name, data=np.asarray(values, dtype="S16"))
        group.create_dataset("t", data=[2030])
        group.create_dataset("Value", data=[100.0])
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")

    source = DataReader().read_data_files([store["psh_reference_capacity_h5"]], folder_path=tmp_path)[
        "psh_reference_capacity_h5"
    ]

    assert isinstance(source, TabularSource)
    assert source.data.collect().select(
        "technology", "vintage", "region", "year", "reference_capacity"
    ).rows() == [("pumped-hydro", "init-1", "p1", 2030, 100.0)]


def test_pumped_storage_reference_selects_legacy_capacity(tmp_path: Path) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    with h5py.File(outputs / "outputs.h5", "w") as handle:
        write_report(
            handle,
            "cap_ivrt",
            i=["pumped-hydro"],
            v=["init-1"],
            r=["p1"],
            t=[2030],
            Value=[100.0],
        )
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")
    source_names = (
        "psh_reference_capacity_h5",
        "psh_reference_capacity_legacy_h5",
        "psh_reference_capacity_csv",
    )
    sources = DataReader().read_data_files([store[name] for name in source_names], folder_path=tmp_path)

    tables = assemble_tables(
        sources,
        mapping_path=ReEDSConfig.package_config_path() / "table_mapping.json",
        backend=PolarsTabularBackend(),
        table_names=["psh_reference_capacity"],
    )

    assert list(tables["psh_reference_capacity"].iter_rows()) == [
        {
            "technology": "pumped-hydro",
            "vintage": "init-1",
            "region": "p1",
            "year": 2030,
            "reference_capacity": 100.0,
        }
    ]


@pytest.mark.parametrize("source_name", ["cost_fom", "fom_upgrade_characteristics"])
def test_plant_characteristics_keep_class_and_cost_columns(tmp_path: Path, source_name: str) -> None:
    inputs = tmp_path / "inputs_case"
    inputs.mkdir()
    (inputs / "plantcharout.csv").write_text(
        "*i,c,t,variable,value\ngeohydro_allkm,7,2030,fom,108299\n", encoding="utf-8"
    )
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")

    source = DataReader().read_data_files([store[source_name]], folder_path=tmp_path)[source_name]

    assert isinstance(source, TabularSource)
    assert source.data.collect().select(
        "technology", "resource_class", "year", "variable", "fom_cost"
    ).rows() == [("geohydro_allkm", "7", "2030", "fom", "108299")]


@pytest.mark.parametrize(
    ("source_name", "group_name", "axis", "axis_value"),
    [
        ("fom_cost_class_delta", "cost_fom_class_frac_delta", "v", "new1"),
        ("capital_cost_class_delta", "cost_cap_class_frac_delta", "t", 2030),
    ],
)
def test_cost_adjustments_read_the_class_and_vintage_or_year(
    tmp_path: Path, source_name: str, group_name: str, axis: str, axis_value: str | int
) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    with h5py.File(outputs / "outputs.h5", "w") as handle:
        group = handle.create_group(group_name)
        group.create_dataset("columns", data=np.asarray(["i", "c", axis, "Value"], dtype="S16"))
        group.create_dataset("i", data=np.asarray(["geohydro_allkm"], dtype="S16"))
        group.create_dataset("c", data=np.asarray(["7"], dtype="S16"))
        values = np.asarray([axis_value], dtype="S16") if isinstance(axis_value, str) else [axis_value]
        group.create_dataset(axis, data=values)
        group.create_dataset("Value", data=[0.5])
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")

    source = DataReader().read_data_files([store[source_name]], folder_path=tmp_path)[source_name]

    assert isinstance(source, TabularSource)
    row = next(iter(source.iter_rows()))
    assert row["technology"] == "geohydro_allkm"
    assert row["resource_class"] == "7"
    assert row["vintage" if axis == "v" else "year"] == axis_value
    assert row["fom_fraction_delta" if axis == "v" else "capital_fraction_delta"] == pytest.approx(0.5)


def write_report(handle: h5py.File, name: str, **columns: list[str] | list[int] | list[float]) -> None:
    group = handle.create_group(name)
    group.create_dataset("columns", data=np.asarray(list(columns), dtype="S16"))
    for field, values in columns.items():
        dtype = {"t": "int64", "Value": "float64"}.get(field, "S32")
        group.create_dataset(field, data=np.asarray(values, dtype=dtype))


@pytest.mark.parametrize(
    ("source_name", "group_name", "axis", "values"),
    [
        ("fom_cost_class_delta", "cost_fom_class_frac_delta", "v", ["new1", "NEW1"]),
        ("capital_cost_class_delta", "cost_cap_class_frac_delta", "t", [2030, 2030]),
    ],
)
@pytest.mark.parametrize("second_delta", [0.5, 0.75], ids=["identical", "conflicting"])
def test_duplicate_class_adjustments_fail_before_joining_capacity(
    tmp_path: Path,
    source_name: str,
    group_name: str,
    axis: str,
    values: list[str] | list[int],
    second_delta: float,
) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    with h5py.File(outputs / "outputs.h5", "w") as handle:
        write_report(
            handle,
            group_name,
            i=["geohydro_allkm", "GEOHYDRO_ALLKM"],
            c=["2", "2"],
            **{axis: values},
            Value=[0.5, second_delta],
        )
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")

    with pytest.raises(ReaderError, match=f"Duplicate {group_name}"):
        DataReader().read_data_files([store[source_name]], folder_path=tmp_path)


@pytest.fixture
def class_cost_run(reeds_run_path: Path, tmp_path: Path) -> Path:
    run = tmp_path / "run"
    shutil.copytree(
        reeds_run_path, run, ignore=shutil.ignore_patterns("recf.h5", "ivt.csv", "plantcharout.csv")
    )
    inputs = run / "inputs_case"
    (inputs / "plantcharout.csv").write_text(
        "*i,c,t,variable,value\n"
        "geothermal,1,2032,fom,100\ngeothermal,2,2032,fom,150\n"
        "geothermal,1,2032,capcost,200\ngeothermal,2,2032,capcost,400\n"
    )
    with h5py.File(inputs / "recf.h5", "w") as handle:
        handle.create_dataset("columns", data=np.asarray(["upv|1|p1"], dtype="S16"))
        handle.create_dataset("data", data=[[0.2], [0.5]])
        handle.create_dataset(
            "index_datetime", data=np.asarray(["2012-01-01T00:00:00", "2012-01-01T01:00:00"], dtype="S19")
        )
    with h5py.File(run / "outputs/outputs.h5", "w") as handle:
        write_report(
            handle,
            "cap_icvrt",
            i=["geothermal"] * 2,
            c=["1", "2"],
            v=["new1"] * 2,
            r=["p1"] * 2,
            t=[2032] * 2,
            Value=[20.0, 10.0],
        )
        write_report(handle, "cost_cap", i=["geothermal"], t=[2032], Value=[200.0])
    return run


def parse_class_costs(run: Path) -> System:
    config = ReEDSConfig(solve_year=2032, weather_year=2012)
    system = ReEDSParser.from_context(PluginContext(config=config, store=DataStore(path=run))).run().system
    assert system is not None
    return system


@pytest.mark.parametrize(
    ("vintage", "year", "missing"),
    [
        (None, 2032, "cost_fom_class_frac_delta"),
        ("new1", None, "cost_cap_class_frac_delta"),
        ("new2", 2032, "cost_fom_class_frac_delta"),
        ("new1", 2030, "cost_cap_class_frac_delta"),
    ],
)
def test_missing_class_adjustments_reject_differing_costs(
    class_cost_run: Path, vintage: str | None, year: int | None, missing: str
) -> None:
    if vintage is not None:
        (class_cost_run / "inputs_case/ivt.csv").write_text(",2032\ngeothermal,1\n")
    with h5py.File(class_cost_run / "outputs/outputs.h5", "a") as handle:
        if year is not None:
            write_report(
                handle, "cost_cap_class_frac_delta", i=["geothermal"], c=["2"], t=[year], Value=[1.0]
            )
        if vintage is not None:
            write_report(
                handle, "cost_fom_class_frac_delta", i=["geothermal"], c=["2"], v=[vintage], Value=[0.5]
            )

    with pytest.raises(PluginError, match=rf"{missing}.*geothermal.*'2'"):
        parse_class_costs(class_cost_run)


@pytest.mark.parametrize("has_vintage_map", [True, False])
def test_missing_fom_adjustment_uses_all_years_of_the_build_vintage(
    class_cost_run: Path, has_vintage_map: bool
) -> None:
    inputs = class_cost_run / "inputs_case"
    if has_vintage_map:
        (inputs / "ivt.csv").write_text(",2031,2032\ngeothermal,1,1\n")
    (inputs / "plantcharout.csv").write_text(
        "*i,c,t,variable,value\n"
        "geothermal,1,2031,fom,100\ngeothermal,2,2031,fom,0\n"
        "geothermal,1,2032,fom,100\ngeothermal,2,2032,fom,100\n"
    )

    error = "cost_fom_class_frac_delta" if has_vintage_map else "ivt.csv"
    with pytest.raises(PluginError, match=rf"{error}.*new1"):
        parse_class_costs(class_cost_run)


@pytest.mark.parametrize("report", ["cost_fom_class_frac_delta", "cost_cap_class_frac_delta"])
def test_explicit_zero_delta_cannot_mask_differing_class_costs(class_cost_run: Path, report: str) -> None:
    with h5py.File(class_cost_run / "outputs/outputs.h5", "a") as handle:
        write_report(
            handle,
            "cost_cap_class_frac_delta",
            i=["geothermal"],
            c=["2"],
            t=[2032],
            Value=[0.0 if report == "cost_cap_class_frac_delta" else 1.0],
        )
        write_report(
            handle,
            "cost_fom_class_frac_delta",
            i=["geothermal"],
            c=["2"],
            v=["new1"],
            Value=[0.0 if report == "cost_fom_class_frac_delta" else 0.5],
        )

    with pytest.raises(PluginError, match=report):
        parse_class_costs(class_cost_run)


def test_sparse_reports_preserve_capacity_and_adjust_only_the_matching_class(class_cost_run: Path) -> None:
    with h5py.File(class_cost_run / "outputs/outputs.h5", "a") as handle:
        write_report(
            handle,
            "cost_fom_class_frac_delta",
            i=["geothermal"] * 2,
            c=["2"] * 2,
            v=["new1", "new2"],
            Value=[0.5, 0.8],
        )
        write_report(
            handle,
            "cost_cap_class_frac_delta",
            i=["geothermal"] * 2,
            c=["2"] * 2,
            t=[2030, 2032],
            Value=[0.5, 1.0],
        )

    system = parse_class_costs(class_cost_run)

    assert sorted(
        (g.resource_class, g.capacity, g.fom_cost, g.capital_cost)
        for g in system.get_components(ReEDSVariableGenerator)
    ) == [("1", 20.0, 100.0, 200.0), ("2", 10.0, 150.0, 400.0)]


def test_zero_vintage_and_year_deltas_need_no_reports(class_cost_run: Path) -> None:
    inputs = class_cost_run / "inputs_case"
    (inputs / "ivt.csv").write_text(",2009,2030,2031,2032\ngeothermal,1,1,1,2\n")
    (inputs / "plantcharout.csv").write_text(
        "*i,c,t,variable,value\n"
        "geothermal,1,2009,fom,100\ngeothermal,2,2009,fom,300\n"
        "geothermal,1,2030,fom,100\ngeothermal,2,2030,fom,50\n"
        "geothermal,1,2031,fom,100\ngeothermal,2,2031,fom,150\n"
        "geothermal,1,2032,fom,100\ngeothermal,2,2032,fom,200\n"
        "geothermal,1,2032,capcost,200\ngeothermal,2,2032,capcost,200\n"
    )

    system = parse_class_costs(class_cost_run)

    assert sorted(
        (g.resource_class, g.fom_cost, g.capital_cost) for g in system.get_components(ReEDSVariableGenerator)
    ) == [("1", 100.0, 200.0), ("2", 100.0, 200.0)]


def test_initial_capacity_needs_no_new_build_adjustments(class_cost_run: Path) -> None:
    with h5py.File(class_cost_run / "outputs/outputs.h5", "r+") as handle:
        handle["cap_icvrt/v"][1] = b"init-1"

    system = parse_class_costs(class_cost_run)

    initial = system.get_component(ReEDSVariableGenerator, "geothermal_2_init-1_p1_2032")
    assert (initial.fom_cost, initial.capital_cost) == (100.0, 200.0)


def test_zero_fom_reference_uses_the_lowest_nonzero_class(class_cost_run: Path) -> None:
    (class_cost_run / "inputs_case/plantcharout.csv").write_text(
        "*i,c,t,variable,value\n"
        "geothermal,1,2032,fom,0\n"
        "geothermal,2,2032,fom,100\n"
        "geothermal,1,2032,capcost,200\n"
        "geothermal,2,2032,capcost,200\n"
    )

    system = parse_class_costs(class_cost_run)

    assert {
        generator.resource_class: generator.fom_cost
        for generator in system.get_components(ReEDSVariableGenerator)
    } == {
        "1": 0.0,
        "2": 100.0,
    }


def test_zero_class_capital_cost_is_not_replaced_by_reference(class_cost_run: Path) -> None:
    (class_cost_run / "inputs_case/plantcharout.csv").write_text(
        "*i,c,t,variable,value\n"
        "geothermal,1,2032,fom,100\n"
        "geothermal,2,2032,fom,100\n"
        "geothermal,1,2032,capcost,200\n"
        "geothermal,2,2032,capcost,0\n"
    )

    system = parse_class_costs(class_cost_run)

    assert {
        generator.resource_class: generator.capital_cost
        for generator in system.get_components(ReEDSVariableGenerator)
    } == {"1": 200.0, "2": 0.0}


@pytest.mark.parametrize(
    ("vintage_columns", "vintage_row", "vintage", "expected_fom"),
    [
        ("2030,2031,2032", "geothermal,1,1,2", "new1", 300.0),
        ("2031,2032,2033", "geothermal,1,1,2", "new1", 600.0),
        ("2030,2031,2032", "geothermal,2,2,2", "new2", 400.0),
    ],
    ids=["multiple-vintages", "only-new1-within-run", "only-new2-within-run"],
)
def test_fom_class_cost_uses_reeds_vintage_cost_rule(
    class_cost_run: Path, vintage_columns: str, vintage_row: str, vintage: str, expected_fom: float
) -> None:
    inputs = class_cost_run / "inputs_case"
    (inputs / "ivt.csv").write_text(f",{vintage_columns}\n{vintage_row}\n")
    (inputs / "plantcharout.csv").write_text(
        "*i,c,t,variable,value\n"
        "geothermal,1,2030,fom,100\n"
        "geothermal,2,2030,fom,200\n"
        "geothermal,1,2031,fom,200\n"
        "geothermal,2,2031,fom,400\n"
        "geothermal,1,2032,fom,300\n"
        "geothermal,2,2032,fom,600\n"
        "geothermal,1,2032,capcost,200\n"
        "geothermal,2,2032,capcost,200\n"
    )
    with h5py.File(class_cost_run / "outputs/outputs.h5", "a") as handle:
        handle["cap_icvrt/v"][:] = vintage.encode()
        write_report(
            handle,
            "cost_fom_class_frac_delta",
            i=["geothermal"],
            c=["2"],
            v=[vintage],
            Value=[1.0],
        )

    system = parse_class_costs(class_cost_run)

    class_two = next(
        generator
        for generator in system.get_components(ReEDSVariableGenerator)
        if generator.resource_class == "2"
    )
    assert class_two.fom_cost == expected_fom


def test_initial_capacity_ignores_new_vintage_capital_delta(class_cost_run: Path) -> None:
    with h5py.File(class_cost_run / "outputs/outputs.h5", "a") as handle:
        del handle["cap_icvrt"]
        write_report(
            handle,
            "cap_icvrt",
            i=["geothermal"] * 3,
            c=["1", "2", "2"],
            v=["new1", "init-1", "new1"],
            r=["p1"] * 3,
            t=[2032] * 3,
            Value=[20.0, 5.0, 10.0],
        )
        write_report(
            handle,
            "cost_fom_class_frac_delta",
            i=["geothermal"],
            c=["2"],
            v=["new1"],
            Value=[0.5],
        )
        write_report(
            handle,
            "cost_cap_class_frac_delta",
            i=["geothermal"],
            c=["2"],
            t=[2032],
            Value=[1.0],
        )

    system = parse_class_costs(class_cost_run)
    class_two_costs = {
        generator.vintage: generator.capital_cost
        for generator in system.get_components(ReEDSVariableGenerator)
        if generator.resource_class == "2"
    }

    assert class_two_costs == {"init-1": 200.0, "new1": 400.0}


def test_renewable_profile_labels_preserve_class_and_region() -> None:
    backend = PolarsTabularBackend()
    wide = pl.DataFrame(
        {
            "datetime": [datetime(2012, 1, 1)],
            "wind-ons|1|P1": [0.2],
            "wind-ons|2|P1": [0.8],
        }
    )
    tables = assemble_tables(
        {"renewable_profiles_wide": TabularSource(wide.lazy(), backend)},
        mapping_path=ReEDSConfig.package_config_path() / "table_mapping.json",
        backend=backend,
        placeholders={"primary_weather_year": 2012},
        table_names=["renewable_profiles"],
    )

    assert list(tables["renewable_profiles"].iter_rows()) == [
        {
            "technology": "wind-ons",
            "resource_class": "1",
            "region": "P1",
            "datetime": datetime(2012, 1, 1),
            "capacity_factor": 0.2,
        },
        {
            "technology": "wind-ons",
            "resource_class": "2",
            "region": "P1",
            "datetime": datetime(2012, 1, 1),
            "capacity_factor": 0.8,
        },
    ]


@pytest.mark.parametrize(
    ("technology", "category", "forced", "planned"),
    [
        *((f"csp{i}", "solar", 0.013, 0.025) for i in range(1, 5)),
        ("wind-ofs-fixed", "wind", 0.0, 0.0),
        ("wind-ofs-floating", "wind", 0.0, 0.0),
    ],
)
def test_pcm_defaults_match_collapsed_technology(
    technology: str, category: str, forced: float, planned: float
) -> None:
    system = System(name="pcm-defaults")
    region = ReEDSRegion(name="p1")
    system.add_component(region)
    generator = ReEDSVariableGenerator(
        name=f"{technology}_1_p1_2030",
        technology=technology,
        category=category,
        region=region,
        capacity=100.0,
    )
    system.add_component(generator)

    result = add_pcm_defaults(
        system,
        PCMDefaultsConfig(pcm_defaults_fpath=ReEDSConfig.package_config_path() / "pcm_defaults.json"),
    )

    assert result.is_ok()
    assert generator.forced_outage_rate == pytest.approx(forced)
    assert generator.planned_outage_rate == pytest.approx(planned)


def test_class_cost_baseline_uses_the_lowest_numeric_class() -> None:
    backend = PolarsTabularBackend()
    costs = pl.DataFrame(
        {
            "technology": ["geohydro_allkm"] * 3,
            "resource_class": ["10", "7", "2"],
            "year": ["2030"] * 3,
            "variable": ["fom"] * 3,
            "fom_cost": ["300", "200", "100"],
        }
    )

    tables = assemble_tables(
        {
            "cost_fom": TabularSource(costs.lazy(), backend),
            "requested_solve_year_rows": TabularSource(pl.DataFrame({"solve_year": [2030]}).lazy(), backend),
        },
        mapping_path=ReEDSConfig.package_config_path() / "table_mapping.json",
        backend=backend,
        table_names=["fom_cost_lookup"],
    )

    assert next(iter(tables["fom_cost_lookup"].iter_rows()))["fom_cost"] == 100.0


def test_variable_generation_keeps_classes_separate_when_aggregating_vintages() -> None:
    backend = PolarsTabularBackend()
    rows = pl.DataFrame(
        {
            "technology": ["wind-ons", "wind-ons", "wind-ons"],
            "resource_class": ["1", "1", "2"],
            "region": ["p1", "p1", "p1"],
            "year": [2030] * 3,
            "capacity": [10.0, 20.0, 30.0],
            "component_family": ["variable"] * 3,
            "category": ["wind"] * 3,
            "is_dispatchable": [False] * 3,
            "heat_rate": [1.0] * 3,
            "fuel_type": ["other"] * 3,
            "fuel_price": [1.0] * 3,
            "forced_outage_rate": [0.0] * 3,
            "planned_outage_rate": [0.0] * 3,
            "max_age": [30.0] * 3,
            "vom_cost": [0.0] * 3,
            "ext": [{}, {}, {}],
            "fom_cost": [10.0, 10.0, 20.0],
            "capacity_factor_adjustment": [1.0] * 3,
            "inverter_loading_ratio": [1.0] * 3,
        }
    )
    tables = assemble_tables(
        {},
        mapping_path=ReEDSConfig.package_config_path() / "table_mapping.json",
        backend=backend,
        initial_tables={"generator_rows": TabularSource(rows.lazy(), backend)},
        table_names=["generator_variable_aggregate_rows"],
    )

    assert [
        (row["resource_class"], row["capacity"], row["fom_cost"])
        for row in tables["generator_variable_aggregate_rows"].iter_rows()
    ] == [("1", 30.0, 10.0), ("2", 30.0, 20.0)]
