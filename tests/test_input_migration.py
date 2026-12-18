"""In-memory upgrades of historical ReEDS input samples."""

import hashlib
import shutil
from pathlib import Path
from typing import Literal

import h5py
import numpy as np
import polars as pl
import pytest

from r2x_core import DataFile, DataReader, TabularSource
from r2x_core.polars_adapter import PolarsTabularBackend
from r2x_reeds import ReEDSConfig
from r2x_reeds.upgrader.resource_classes import (
    migrate_capacity_source,
    migrate_renewable_profiles,
    read_legacy_capacity,
    read_legacy_characteristics,
)


@pytest.mark.reeds_version(commit="dfbc3a83")
@pytest.mark.parametrize("group", ["cap_ivrt", "cap_deg_ivrt"])
def test_legacy_capacity_migrates_to_class_indexed_rows_without_writing(
    tmp_path: Path, legacy_reeds_capacity: pl.DataFrame, group: str
) -> None:
    path = tmp_path / "outputs.h5"
    with h5py.File(path, "w") as bundle:
        capacity = bundle.create_group(group)
        capacity.create_dataset("columns", data=np.asarray(legacy_reeds_capacity.columns, dtype="S5"))
        for name in ("i", "v", "r"):
            capacity.create_dataset(name, data=np.asarray(legacy_reeds_capacity[name].to_list(), dtype="S24"))
        for name in ("t", "Value"):
            capacity.create_dataset(name, data=legacy_reeds_capacity[name].to_numpy())
    original = hashlib.sha256(path.read_bytes()).digest()
    data_file = DataFile.model_validate(
        {
            "name": "capacity",
            "relative_fpath": "outputs.h5",
            "reader": {
                "format": "hdf5",
                "options": {"group_key": group, "columns_key": "columns", "columns_as_datasets": True},
            },
        }
    )
    source = DataReader().read_data_files([data_file], folder_path=tmp_path)["capacity"]
    assert isinstance(source, TabularSource)

    migrated = migrate_capacity_source(source)

    assert list(migrated.iter_rows()) == [
        {"i": "wind-ons", "c": "1", "v": "init-1", "r": "p9", "t": 2032, "Value": 3.0},
        {"i": "wind-ons", "c": "2", "v": "init-1", "r": "p9", "t": 2032, "Value": 60.0},
        {"i": "geohydro_allkm", "c": "7", "v": "new1", "r": "p10", "t": 2032, "Value": 73.1},
        {"i": "pumped-hydro", "c": "0", "v": "init-1", "r": "p3", "t": 2032, "Value": 314.0},
    ]
    assert hashlib.sha256(path.read_bytes()).digest() == original


def test_parser_upgrade_hook_leaves_current_run_files_unchanged(tmp_path: Path) -> None:
    from r2x_core import DataStore, PluginContext
    from r2x_reeds import ReEDSParser

    (tmp_path / "meta.csv").write_text("computer,repo,branch,commit,description\nhost,repo,main,abc,run\n")
    inputs = tmp_path / "inputs_case"
    inputs.mkdir()
    old_map = inputs / "hmap_allyrs.csv"
    old_map.write_text("*timestamp,h\n2012-01-01T00:00:00,h1\n")
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    with h5py.File(outputs / "outputs.h5", "w") as bundle:
        bundle.create_group("cap_icvrt")
    parser = ReEDSParser.from_context(
        PluginContext(config=ReEDSConfig(solve_year=2032, weather_year=2012), store=DataStore(path=tmp_path))
    )
    assert parser.on_prepare().is_ok()

    result = parser.on_upgrade()

    assert result.is_ok()
    assert old_map.is_file()
    assert not (inputs / "rep/hmap_allyrs.csv").exists()


def test_legacy_capacity_rejects_duplicate_keys_after_class_normalization(tmp_path: Path) -> None:
    from r2x_core import DataStore

    outputs = tmp_path / "outputs"
    outputs.mkdir()
    (outputs / "cap_ivrt.csv").write_text(
        "i,v,r,t,Value\nwind-ons_1,new1,p1,2032,10\nwind-ons_01,new1,p1,2032,20\n"
    )
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")
    record = store["online_capacity"].model_dump()
    record.update(relative_fpath="outputs/cap_icvrt.csv", reader={"format": "csv"})
    data_file = DataFile.model_validate(record)

    with pytest.raises(ValueError, match="duplicate"):
        read_legacy_capacity(data_file, folder_path=tmp_path)


def test_legacy_capacity_rejects_a_current_group_in_a_mixed_run(tmp_path: Path) -> None:
    from r2x_core import DataStore

    outputs = tmp_path / "outputs"
    outputs.mkdir()
    with h5py.File(outputs / "outputs.h5", "w") as bundle:
        bundle.create_group("cap_deg_icvrt")
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")

    with pytest.raises(ValueError, match="mixed"):
        read_legacy_capacity(store["online_capacity_degraded"], folder_path=tmp_path)


@pytest.mark.reeds_version(commit="dfbc3a83")
@pytest.mark.parametrize(
    ("source_name", "group"),
    [("online_capacity", "cap_ivrt"), ("online_capacity_degraded", "cap_deg_ivrt")],
)
def test_legacy_capacity_uses_current_core_source_contract(
    tmp_path: Path, legacy_reeds_capacity: pl.DataFrame, source_name: str, group: str
) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    path = outputs / "outputs.h5"
    with h5py.File(path, "w") as bundle:
        capacity = bundle.create_group(group)
        capacity.create_dataset("columns", data=np.asarray(legacy_reeds_capacity.columns, dtype="S5"))
        for name in ("i", "v", "r"):
            capacity.create_dataset(name, data=np.asarray(legacy_reeds_capacity[name].to_list(), dtype="S24"))
        for name in ("t", "Value"):
            capacity.create_dataset(name, data=legacy_reeds_capacity[name].to_numpy())

    from r2x_core import DataStore

    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")
    migrated = read_legacy_capacity(store[source_name], folder_path=tmp_path)

    assert list(migrated.iter_rows()) == [
        {
            "technology": "wind-ons",
            "resource_class": "1",
            "vintage": "init-1",
            "region": "p9",
            "year": 2032,
            "capacity": 3.0,
            "fuel_type": None,
        },
        {
            "technology": "wind-ons",
            "resource_class": "2",
            "vintage": "init-1",
            "region": "p9",
            "year": 2032,
            "capacity": 60.0,
            "fuel_type": None,
        },
        {
            "technology": "geohydro_allkm",
            "resource_class": "7",
            "vintage": "new1",
            "region": "p10",
            "year": 2032,
            "capacity": 73.1,
            "fuel_type": None,
        },
        {
            "technology": "pumped-hydro",
            "resource_class": "0",
            "vintage": "init-1",
            "region": "p3",
            "year": 2032,
            "capacity": 314.0,
            "fuel_type": None,
        },
    ]


@pytest.mark.parametrize(
    ("technology", "expected", "resource_class"),
    [
        ("wind-ofs_1", "wind-ofs-fixed", "1"),
        ("wind-ofs_5", "wind-ofs-fixed", "5"),
        ("wind-ofs_6", "wind-ofs-floating", "6"),
        ("wind-ofs_10", "wind-ofs-floating", "10"),
        ("upv_01", "upv", "1"),
        ("battery_4", "battery_4", "0"),
    ],
)
def test_legacy_technology_names_map_to_current_classes(
    technology: str, expected: str, resource_class: str
) -> None:
    source = TabularSource(pl.DataFrame({"i": [technology]}).lazy(), PolarsTabularBackend())
    assert list(migrate_capacity_source(source).iter_rows()) == [{"i": expected, "c": resource_class}]


@pytest.mark.parametrize(
    "technology", ["wind-ofs_0", "wind-ofs_11", "wind-ons_0", "wind-ons", "wind-ofs-fixed"]
)
def test_invalid_resource_classes_are_rejected(technology: str) -> None:
    source = TabularSource(pl.DataFrame({"i": [technology]}).lazy(), PolarsTabularBackend())
    with pytest.raises(ValueError, match="resource class"):
        migrate_capacity_source(source)


def test_legacy_profile_keys_cannot_collapse_to_the_same_current_key() -> None:
    source = TabularSource(
        pl.DataFrame({"upv_01|p1": [0.1], "UPV_1|P1": [0.2]}).lazy(), PolarsTabularBackend()
    )
    with pytest.raises(ValueError, match="collide"):
        migrate_renewable_profiles(source)


@pytest.mark.reeds_version(commit="dfbc3a83")
def test_legacy_profiles_keep_class_and_hourly_values(
    legacy_reeds_renewable_profiles: pl.DataFrame,
) -> None:
    source = TabularSource(legacy_reeds_renewable_profiles.lazy(), PolarsTabularBackend())

    migrated = migrate_renewable_profiles(source)

    assert migrated.fields() == ["datetime", "wind-ons|1|p9", "wind-ons|2|p9", "distpv|0|p9"]
    assert migrated.values("wind-ons|1|p9") == [0.0804, 0.0895]
    assert migrated.values("wind-ons|2|p9") == [0.1562, 0.165]
    assert source.fields() == ["datetime", "wind-ons_1|p9", "wind-ons_2|p9", "distpv|p9"]


def test_legacy_class_specific_upgrade_links_are_not_silently_misjoined(tmp_path: Path) -> None:
    from r2x_core import DataStore
    from r2x_reeds.upgrader.legacy_inputs import prepare_legacy_sources

    inputs = tmp_path / "inputs_case"
    inputs.mkdir()
    (inputs / "upgrade_link.csv").write_text("*TO,FROM,DELTA\nupv_1_upv_2,upv_1,upv_2\n")
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")

    with pytest.raises(ValueError, match=r"class-specific.*upgrade"):
        prepare_legacy_sources([store["fom_upgrade_links"]], folder_path=tmp_path, table_mapping=[])


def test_legacy_capacity_rejects_current_plant_characteristics(tmp_path: Path) -> None:
    from r2x_core import DataStore

    inputs = tmp_path / "inputs_case"
    inputs.mkdir()
    (inputs / "plantcharout.csv").write_text("*i,c,t,variable,value\nupv,1,2032,fom,5\n")
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")

    with pytest.raises(ValueError, match="mixed"):
        read_legacy_characteristics(store["cost_fom"], folder_path=tmp_path)


@pytest.mark.reeds_version(commit="dfbc3a83")
@pytest.mark.parametrize("source_name", ["cost_fom", "fom_upgrade_characteristics"])
def test_legacy_characteristics_preserve_each_class_cost(
    tmp_path: Path, legacy_reeds_plant_characteristics: pl.DataFrame, source_name: str
) -> None:
    from r2x_core import DataStore

    inputs = tmp_path / "inputs_case"
    inputs.mkdir()
    path = inputs / "plantcharout.csv"
    legacy_reeds_plant_characteristics.write_csv(path)
    original = path.read_bytes()
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")

    source = read_legacy_characteristics(store[source_name], folder_path=tmp_path)

    assert list(source.iter_rows()) == [
        {
            "technology": "geohydro_allkm",
            "resource_class": "1",
            "year": "2032",
            "variable": "fom",
            "fom_cost": "66616.0",
        },
        {
            "technology": "geohydro_allkm",
            "resource_class": "7",
            "year": "2032",
            "variable": "fom",
            "fom_cost": "105492.0",
        },
        {
            "technology": "wind-ons",
            "resource_class": "1",
            "year": "2032",
            "variable": "fom",
            "fom_cost": "18636.0",
        },
        {
            "technology": "geohydro_allkm",
            "resource_class": "1",
            "year": "2029",
            "variable": "fom",
            "fom_cost": "66668.0",
        },
        {
            "technology": "geohydro_allkm",
            "resource_class": "7",
            "year": "2029",
            "variable": "fom",
            "fom_cost": "109703.0",
        },
    ]
    assert path.read_bytes() == original


@pytest.mark.reeds_version(commit="dfbc3a83")
def test_legacy_geothermal_costs_retain_class_and_solve_year(
    tmp_path: Path, legacy_reeds_plant_characteristics: pl.DataFrame
) -> None:
    import json

    from pydantic import TypeAdapter

    from r2x_core import DataStore, TableMappingRecord
    from r2x_reeds.upgrader.legacy_inputs import legacy_class_fom, legacy_table_mapping

    inputs = tmp_path / "inputs_case"
    inputs.mkdir()
    legacy_reeds_plant_characteristics.write_csv(inputs / "plantcharout.csv")
    store = DataStore(path=tmp_path)
    store.load_file_mapping(ReEDSConfig.package_config_path() / "file_mapping.json")
    costs = read_legacy_characteristics(store["cost_fom"], folder_path=tmp_path)
    records = legacy_table_mapping(
        json.loads((ReEDSConfig.package_config_path() / "table_mapping.json").read_text())
    )
    records = TypeAdapter(list[TableMappingRecord]).validate_python(
        [record for record in records if record["name"] == "generator_class_cost_rows"]
    )
    generators = pl.DataFrame(
        {
            "technology": ["geohydro_allkm"] * 2,
            "resource_class": ["7", "7"],
            "vintage": ["new1", "new1"],
            "year": [2029, 2032],
            "fom_cost": [66668.0, 66616.0],
            "capital_cost": [3255996.0, 3156983.0],
        }
    )
    sources = DataReader().read_and_assemble_records(
        [],
        records,
        folder_path=tmp_path,
        backend=PolarsTabularBackend(),
        initial_sources={
            "generator_fom_costed": TabularSource(generators.lazy(), PolarsTabularBackend()),
            "legacy_class_fom": legacy_class_fom(costs),
        },
    )
    assert [
        (row["year"], row["adjusted_fom_cost"], row["adjusted_capital_cost"])
        for row in sources["generator_class_cost_rows"].iter_rows()
    ] == [(2029, 109703.0, 3255996.0), (2032, 105492.0, 3156983.0)]


@pytest.mark.integration
@pytest.mark.reeds_version(commit="dfbc3a83")
def test_legacy_run_parses_without_changing_files(reeds_run_path: Path, tmp_path: Path) -> None:
    from r2x_core import PluginContext
    from r2x_reeds import ReEDSParser
    from r2x_reeds.models import ReEDSVariableGenerator
    from tests.fixtures.data_fixtures import current_data_store

    run = tmp_path / "run"
    shutil.copytree(reeds_run_path, run)
    inputs = run / "inputs_case"
    (inputs / "rep/hmap_allyrs.csv").rename(inputs / "hmap_allyrs.csv")
    with h5py.File(inputs / "inputs.h5", "r+") as bundle:
        technologies = bundle["unitspec_upgrades/i"].asstr()[:].tolist()
        del bundle["unitspec_upgrades"]
    (inputs / "unitspec_upgrades.csv").write_text("*i\n" + "\n".join(technologies) + "\n")
    for current, legacy in (
        ("transmission_cost_ac.csv", "transmission_distance_cost_500kVac.csv"),
        ("transmission_distance.csv", "transmission_distance_cost_500kVdc.csv"),
    ):
        (inputs / current).rename(inputs / legacy)
        (inputs / legacy).write_text("r,rr,length_miles,USD2004perMW\np1,p2,100,2500\n")
    with (run / "outputs/forced_outage.csv").open("a", encoding="utf-8") as output:
        output.write("wind-ons_1,0.1\nwind-ons_2,0.2\n")
    before = {
        path.relative_to(run): hashlib.sha256(path.read_bytes()).digest()
        for path in run.rglob("*")
        if path.is_file()
    }
    context = PluginContext(
        config=ReEDSConfig(solve_year=2032, weather_year=2012),
        store=current_data_store(run),
    )

    system = ReEDSParser.from_context(context).run().system

    assert system is not None
    first = system.get_component(ReEDSVariableGenerator, "wind-ons_1_p9_2032")
    second = system.get_component(ReEDSVariableGenerator, "wind-ons_2_p9_2032")
    assert (first.technology, first.resource_class, first.capacity) == ("wind-ons", "1", pytest.approx(88.73))
    assert (second.technology, second.resource_class, second.capacity) == (
        "wind-ons",
        "2",
        pytest.approx(24.49),
    )
    assert first.forced_outage_rate == pytest.approx(0.1)
    assert second.forced_outage_rate == pytest.approx(0.2)
    np.testing.assert_allclose(
        system.get_time_series(first).data[:3],
        np.array([0.054290771484375, 0.0648193359375, 0.07501220703125]) * 88.73,
    )
    np.testing.assert_allclose(
        system.get_time_series(second).data[:3],
        np.array([0.09747314453125, 0.10589599609375, 0.1107177734375]) * 24.49,
    )
    after = {
        path.relative_to(run): hashlib.sha256(path.read_bytes()).digest()
        for path in run.rglob("*")
        if path.is_file()
    }
    assert after == before


@pytest.mark.integration
@pytest.mark.reeds_version(commit="dfbc3a83")
@pytest.mark.parametrize("capacity_mode", ["standard", "degraded"])
def test_legacy_hdf5_run_preserves_class_costs_and_storage(
    reeds_run_path: Path, test_data_path: Path, tmp_path: Path, capacity_mode: Literal["standard", "degraded"]
) -> None:
    from r2x_core import DataStore, PluginContext
    from r2x_reeds import ReEDSParser
    from r2x_reeds.models import ReEDSStorage, ReEDSVariableGenerator

    run = tmp_path / "run"
    shutil.copytree(reeds_run_path, run)
    h5_path = run / "outputs/outputs.h5"
    shutil.copyfile(test_data_path / "test_Upgrader/outputs/outputs.h5", h5_path)
    before = hashlib.sha256(h5_path.read_bytes()).digest()
    context = PluginContext(
        config=ReEDSConfig(
            solve_year=2032,
            weather_year=2012,
            generator_capacity_source=capacity_mode,
            use_psh_energy_capacity_duration=True,
        ),
        store=DataStore(path=run),
    )

    system = ReEDSParser.from_context(context).run().system

    assert system is not None
    geothermal = system.get_component(ReEDSVariableGenerator, "geohydro_allkm_7_new1_p10_2032")
    assert geothermal.capacity == pytest.approx(73.1)
    assert geothermal.fom_cost == pytest.approx(105492.0)
    assert geothermal.capital_cost == pytest.approx(3156983.0)
    initial_geothermal = system.get_component(ReEDSVariableGenerator, "geohydro_allkm_1_init-1_p9_2032")
    assert initial_geothermal.fom_cost == pytest.approx(66616.0)
    assert initial_geothermal.capital_cost == pytest.approx(1672793.0)
    storage = system.get_component(ReEDSStorage, "pumped-hydro_init-1_p3_2032")
    assert storage.storage_duration == pytest.approx(12.0)
    assert hashlib.sha256(h5_path.read_bytes()).digest() == before
