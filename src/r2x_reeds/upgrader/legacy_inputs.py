"""Prepare legacy ReEDS inputs for the class-indexed core table mapping."""

from __future__ import annotations

import csv
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import h5py
import polars as pl
from loguru import logger

from r2x_core import DataFile, DataReader, DecodedSource, InputColumn, ReaderConfig, TabularSource
from r2x_core.polars_adapter import PolarsTabularBackend

from .resource_classes import (
    CLASS_TECHNOLOGY,
    migrate_capacity_source,
    migrate_renewable_profiles,
    read_legacy_capacity,
    read_legacy_characteristics,
)

LEGACY_GROUPS = {"cap_icvrt": "cap_ivrt", "cap_deg_icvrt": "cap_deg_ivrt"}
CLASS_INPUTS = {
    "heat_rate": "i",
    "fuel_price": "i",
    "forced_outages": "i",
    "planned_outages": "i",
    "cost_vom": "i",
    "storage_duration": "i",
    "storage_duration_out": "i",
    "storage_efficiency": "i",
    "cost_capital": "i",
    "cost_capital_energy": "i",
    "renewable_cf_adjustment": "i",
    "ilr": "i",
    "maxage": "technology",
    "minloadfrac": "technology",
    "startcost": "*i",
    "emission_rates": "i",
    "existing_capacity": "technology",
    "psh_energy_capacity_h5": "technology",
    "psh_energy_capacity_csv": "technology",
    "reserve_costs_default": "technology",
    "reserve_costs_market": "technology",
}
LOOKUP_COLUMNS = {
    "generator_heat_rate": "i",
    "generator_fuel_price": "i",
    "generator_forced_outages": "i",
    "generator_planned_outages": "i",
    "generator_maxage": "technology",
    "generator_cost_vom": "i",
    "generator_minloadfrac": "technology",
    "generator_startcost": "*i",
    "generator_storage_duration": "i",
    "generator_storage_duration_out": "i",
    "generator_storage_efficiency": "i",
    "generator_cost_capital": "i",
    "generator_cost_capital_energy": "i",
    "generator_cf_adjustment": "i",
    "generator_ilr": "i",
}
CLASS_LOOKUPS = {*LOOKUP_COLUMNS, "generator_heat_rate_mean"}
UNSUPPORTED_CLASS_INPUTS = {
    "fom_upgrade_links": ("technology", "source_technology", "target_technology"),
    "fom_water_upgrade_links": ("technology", "source_technology", "target_technology"),
    "fom_hintage": ("technology",),
    "fuel_tech_map": ("i",),
}
EMPTY_CLASS_SOURCES = {
    "empty_generator_vintage_region_year_value_rows",
    "empty_generator_region_year_value_rows",
    "empty_generator_value_rows",
    "empty_generator_year_value_rows",
    "empty_generator_year_capital_cost_rows",
    "empty_generator_vintage_year_value_rows",
    "empty_technology_min_load_rows",
    "empty_start_cost_rows",
    "empty_emission_rate_rows",
}


def configured_path(data_file: DataFile, /, *, folder_path: Path) -> Path | None:
    """Resolve a configured literal path without modifying the DataStore."""
    if data_file.fpath is not None:
        return data_file.fpath
    if data_file.relative_fpath is not None:
        return folder_path / data_file.relative_fpath
    return None


def uses_legacy_capacity(data_file: DataFile, /, *, folder_path: Path) -> bool:
    """Identify the historical capacity report by its physical schema."""
    path = configured_path(data_file, folder_path=folder_path)
    if path is None:
        return False
    group = data_file.reader.options.get("group_key")
    if data_file.format_name == "hdf5":
        if not path.is_file() or not isinstance(group, str) or group not in LEGACY_GROUPS:
            return False
        with h5py.File(path, "r") as bundle:
            return group not in bundle and LEGACY_GROUPS[group] in bundle
    if data_file.format_name != "csv":
        return False
    if not path.is_file() and path.stem in LEGACY_GROUPS:
        path = path.with_stem(LEGACY_GROUPS[path.stem])
    if not path.is_file():
        return False
    with path.open(newline="", encoding="utf-8-sig") as stream:
        header = next(csv.reader(stream), [])
    return {"i", "v", "r", "t", "Value"}.issubset(header) and "c" not in header


def omit_unmodeled_offshore(source: TabularSource, /, *, column: str) -> TabularSource:
    """Omit unsupported offshore classes from inputs after capacity validation."""
    if not isinstance(source.data, (pl.DataFrame, pl.LazyFrame)):
        raise TypeError("Legacy technology inputs must be a Polars table")
    frame = source.data.lazy()
    number = pl.col(column).str.extract(r"(?i)^wind-ofs_(\d+)$", 1).cast(pl.Int64)
    unsupported = number.is_not_null() & ~number.is_between(1, 10)
    labels = frame.filter(unsupported).select(column).unique().collect()[column].to_list()
    if labels:
        logger.warning("Ignoring offshore classes absent from the supported capacity schema: {}", labels)
    return PolarsTabularBackend().source_with_frame(source, frame.filter(~unsupported))


def migrate_patterns(source: TabularSource, /, *, column: str) -> TabularSource:
    """Expand legacy class ranges before separating technology and class."""
    if not isinstance(source.data, (pl.DataFrame, pl.LazyFrame)):
        raise TypeError("Legacy technology patterns must be a Polars table")
    frame = source.data.collect() if isinstance(source.data, pl.LazyFrame) else source.data
    expanded = []
    for row in frame.iter_rows(named=True):
        label = row[column]
        if isinstance(label, str) and "*" in label:
            start, end = label.split("*", maxsplit=1)
            first = re.fullmatch(CLASS_TECHNOLOGY, start)
            last = re.fullmatch(CLASS_TECHNOLOGY, end)
            if first and last:
                if first[1].casefold() != last[1].casefold() or int(first[2]) > int(last[2]):
                    raise ValueError(f"Invalid resource-class range {label!r}")
                if int(last[2]) > 100:
                    raise ValueError(f"Resource-class range is too large: {label!r}")
                expanded.extend(
                    {**row, column: f"{first[1]}_{number}"}
                    for number in range(int(first[2]), int(last[2]) + 1)
                )
                continue
        expanded.append(row)
    frame = pl.DataFrame(expanded, schema=frame.schema) if expanded else frame
    expanded_source = PolarsTabularBackend().source_with_frame(source, frame.lazy())
    return migrate_capacity_source(
        omit_unmodeled_offshore(expanded_source, column=column),
        technology_column=column,
        class_column="resource_class",
    )


def collapse_identical_patterns(source: TabularSource, /, *, column: str) -> TabularSource:
    """Collapse technology metadata only when every represented class agrees."""
    if not isinstance(source.data, (pl.DataFrame, pl.LazyFrame)):
        raise TypeError("Legacy technology metadata must be a Polars table")
    frame = source.data.lazy().drop("resource_class")
    columns = [name for name in frame.collect_schema().names() if name != column]
    conflicts = (
        frame.group_by(column)
        .agg(pl.struct(columns).n_unique().alias("count"))
        .filter(pl.col("count") > 1)
        .collect()
    )
    if not conflicts.is_empty():
        raise ValueError(f"Conflicting class-specific technology metadata: {conflicts[column].to_list()}")
    return PolarsTabularBackend().source_with_frame(
        source, frame.unique(subset=[column], keep="first", maintain_order=True)
    )


def legacy_class_fom(source: TabularSource, /) -> TabularSource:
    """Retain legacy fixed O&M by technology, class and solve year."""
    if not isinstance(source.data, (pl.DataFrame, pl.LazyFrame)):
        raise TypeError("Legacy plant characteristics must be a Polars table")
    frame = (
        source.data.lazy()
        .filter((pl.col("resource_class") != "0") & (pl.col("variable").str.to_lowercase() == "fom"))
        .select(
            pl.col("technology").str.to_lowercase(),
            pl.col("resource_class"),
            pl.col("year").cast(pl.Int64),
            pl.col("fom_cost").cast(pl.Float64).alias("legacy_class_fom"),
        )
    )
    keys = ["technology", "resource_class", "year"]
    conflicts = (
        frame.group_by(keys)
        .agg(pl.col("legacy_class_fom").n_unique().alias("count"))
        .filter(pl.col("count") > 1)
        .collect()
    )
    if not conflicts.is_empty():
        raise ValueError("Conflicting fixed O&M values for a legacy technology, class and year")
    return TabularSource(frame.unique(subset=keys, keep="first"), PolarsTabularBackend())


def legacy_location(data_file: DataFile, /, *, folder_path: Path) -> DataFile:
    """Use an earlier file location without moving the file."""
    paths = {
        "hour_map": ("inputs_case/rep/hmap_allyrs.csv", "inputs_case/hmap_allyrs.csv"),
        "hour_map_myr": ("inputs_case/rep/hmap_myr.csv", "inputs_case/hmap_myr.csv"),
    }
    path = configured_path(data_file, folder_path=folder_path)
    locations = paths.get(data_file.name)
    if locations is not None and path == folder_path / locations[0] and not path.exists():
        old_path = folder_path / locations[1]
        if old_path.is_file():
            return data_file.model_copy(update={"fpath": old_path, "relative_fpath": None})
    return data_file


def legacy_transmission_source(data_file: DataFile, /, *, folder_path: Path) -> TabularSource | None:
    """Normalize historical transmission columns without rewriting their CSV files."""
    names = {
        "transmission_distance_cost_ac": (
            "transmission_cost_ac.csv",
            "transmission_distance_cost_500kVac.csv",
        ),
        "transmission_distance_cost_dc": (
            "transmission_distance.csv",
            "transmission_distance_cost_500kVdc.csv",
        ),
    }
    path = configured_path(data_file, folder_path=folder_path)
    filenames = names.get(data_file.name)
    if path is None or filenames is None or path != folder_path / "inputs_case" / filenames[0]:
        return None
    old_name = filenames[1]
    if not path.is_file():
        path = path.with_name(old_name)
    if not path.is_file():
        return None
    with path.open(newline="", encoding="utf-8-sig") as stream:
        header = next(csv.reader(stream), [])
    if data_file.name == "transmission_distance_cost_ac":
        current = {"r", "rr", "USD2004perMW_forward", "USD2004perMW_reverse", "tscbin", "binwidth_USD2004"}
    else:
        current = {"r", "rr", "miles"}
    if current.issubset(header) and path == configured_path(data_file, folder_path=folder_path):
        return None
    region = "r" if "r" in header else "*r"
    required = {region, "rr"}
    if data_file.name == "transmission_distance_cost_ac":
        forward = "USD2004perMW_forward" if "USD2004perMW_forward" in header else "USD2004perMW"
        required.add(forward)
    else:
        distance = "miles" if "miles" in header else "length_miles"
        required.add(distance)
    if missing := required.difference(header):
        raise ValueError(f"Cannot migrate transmission file {path}: missing columns {sorted(missing)}")
    raw_file = DataFile(
        name=data_file.name,
        fpath=path,
        reader=ReaderConfig(format="csv", options={"infer_schema": False}),
    )
    source = DataReader().read_data_files([raw_file], folder_path=folder_path)[data_file.name]
    if not isinstance(source, TabularSource) or not isinstance(source.data, (pl.DataFrame, pl.LazyFrame)):
        raise TypeError(f"Transmission source {data_file.name!r} must be a Polars table")
    columns = [pl.col(region).alias("from_region"), pl.col("rr").alias("to_region")]
    if data_file.name == "transmission_distance_cost_ac":
        columns.append(pl.col(forward).cast(pl.Float64).alias("cost_usd_per_mw_forward"))
        for native, target, dtype in (
            ("USD2004perMW_reverse", "cost_usd_per_mw_reverse", pl.Float64),
            ("tscbin", "cost_bin", pl.String),
            ("binwidth_USD2004", "binwidth_usd2004", pl.Float64),
        ):
            value = pl.col(native).cast(dtype) if native in header else pl.lit(None, dtype=dtype)
            columns.append(value.alias(target))
    else:
        columns.append(pl.col(distance).cast(pl.Float64).alias("distance_miles"))
    return PolarsTabularBackend().source_with_frame(source, source.data.lazy().select(columns))


def legacy_unitspec_source(data_file: DataFile, /, *, folder_path: Path) -> TabularSource | None:
    """Read the older unit-specific upgrade CSV as the current HDF5 table."""
    path = configured_path(data_file, folder_path=folder_path)
    if (
        path is None
        or path != folder_path / "inputs_case/inputs.h5"
        or data_file.format_name != "hdf5"
        or data_file.reader.options.get("group_key") != "unitspec_upgrades"
    ):
        return None
    if path.is_file():
        with h5py.File(path, "r") as bundle:
            if "unitspec_upgrades" in bundle:
                group = bundle["unitspec_upgrades"]
                if not isinstance(group, h5py.Group) or not {"columns", "i"}.issubset(group):
                    raise ValueError(
                        f"Existing unitspec_upgrades group in {path} is missing required datasets"
                    )
                return None
    csv_path = path.with_name("unitspec_upgrades.csv")
    if not csv_path.is_file():
        return None
    with csv_path.open(newline="", encoding="utf-8-sig") as stream:
        header = next(csv.reader(stream), [])
    if len(header) != 1 or header[0].strip().lstrip("*").lower() not in {"i", "technology"}:
        raise ValueError(f"Cannot migrate {csv_path}: expected a single technology column")
    legacy_file = DataFile(
        name=data_file.name,
        fpath=csv_path,
        columns=[InputColumn(name=header[0], dtype="string", rename="technology")],
        reader=ReaderConfig(format="csv"),
        proc_spec=data_file.proc_spec,
    )
    source = DataReader().read_data_files([legacy_file], folder_path=folder_path)[data_file.name]
    if not isinstance(source, TabularSource):
        raise TypeError("Legacy unit-specific upgrades must be tabular")
    return source


def prepare_readonly_sources(
    data_files: Sequence[DataFile], /, *, folder_path: Path
) -> tuple[tuple[DataFile, ...], dict[str, DecodedSource]]:
    """Resolve earlier file locations and schemas without changing run files."""
    sources: dict[str, DecodedSource] = {}
    remaining = []
    for data_file in data_files:
        name = data_file.name
        source = None
        if name in {"transmission_distance_cost_ac", "transmission_distance_cost_dc"}:
            source = legacy_transmission_source(data_file, folder_path=folder_path)
        elif name == "fom_unitspec_upgrades":
            source = legacy_unitspec_source(data_file, folder_path=folder_path)
        if source is None:
            remaining.append(legacy_location(data_file, folder_path=folder_path))
        else:
            sources[name] = source
    return tuple(remaining), sources


def prepare_legacy_sources(
    data_files: Sequence[DataFile], /, *, folder_path: Path, table_mapping: list[dict[str, Any]]
) -> tuple[tuple[DataFile, ...], dict[str, DecodedSource]]:
    """Read affected legacy files into current, class-indexed core sources."""
    class_inputs = dict(CLASS_INPUTS)
    for record in table_mapping:
        column = LOOKUP_COLUMNS.get(record["name"])
        if column is None:
            continue
        candidates = [record["source"]] if "source" in record else []
        for operation in record["operations"]:
            if operation["operation"] in {"first_present", "first_nonempty"}:
                candidates.extend(operation["sources"])
        for name in candidates:
            if not name.startswith("empty_"):
                if name in class_inputs and class_inputs[name] != column:
                    raise ValueError(f"Conflicting technology columns for migrated source {name!r}")
                class_inputs[name] = column
    sources: dict[str, DecodedSource] = {}
    remaining = []
    reader = DataReader()
    for data_file in data_files:
        name = data_file.name
        if name in {
            "online_capacity",
            "online_capacity_degraded",
            "psh_reference_capacity_h5",
            "psh_reference_capacity_csv",
        }:
            sources[name] = read_legacy_capacity(data_file, folder_path=folder_path)
        elif name in {"cost_fom", "fom_upgrade_characteristics"}:
            source = read_legacy_characteristics(data_file, folder_path=folder_path)
            sources[name] = source
            if name == "cost_fom":
                sources["legacy_class_fom"] = legacy_class_fom(source)
        elif name in UNSUPPORTED_CLASS_INPUTS:
            probe = data_file.model_copy(update={"required_when": None})
            source = reader.read_data_files([probe], folder_path=folder_path).get(name)
            if source is not None:
                if not isinstance(source, TabularSource) or not isinstance(
                    source.data, (pl.DataFrame, pl.LazyFrame)
                ):
                    raise TypeError(f"Legacy source {name!r} must be a Polars table")
                predicates = [
                    pl.col(column).cast(pl.String).str.contains(CLASS_TECHNOLOGY)
                    for column in UNSUPPORTED_CLASS_INPUTS[name]
                ]
                if source.data.lazy().filter(pl.any_horizontal(predicates)).limit(1).collect().height:
                    raise ValueError(f"Legacy class-specific data in {name} cannot be migrated safely")
            remaining.append(data_file)
        elif name in class_inputs or name in {
            "fom_technology_subsets",
            "ramprate",
            "renewable_profiles_wide",
        }:
            decoded = reader.read_data_files([data_file], folder_path=folder_path)
            source = decoded.get(name)
            if source is None:
                remaining.append(data_file)
                continue
            if not isinstance(source, TabularSource):
                raise TypeError(f"Legacy source {name!r} must be tabular")
            if name == "renewable_profiles_wide":
                sources[name] = migrate_renewable_profiles(source)
            elif name in {"fom_technology_subsets", "ramprate"}:
                sources[name] = collapse_identical_patterns(
                    migrate_patterns(source, column="technology"), column="technology"
                )
            else:
                column = class_inputs[name]
                if column in {"technology", "*i"}:
                    sources[name] = migrate_patterns(source, column=column)
                else:
                    sources[name] = migrate_capacity_source(
                        omit_unmodeled_offshore(source, column=column),
                        technology_column=column,
                        class_column="resource_class",
                    )
        else:
            remaining.append(data_file)
    return tuple(remaining), sources


def legacy_table_mapping(records: list[dict[str, Any]], /) -> list[dict[str, Any]]:
    """Preserve class-specific legacy values in the current table calculations."""
    for record in records:
        name = record["name"]
        if name in EMPTY_CLASS_SOURCES:
            record["operations"][0]["schema"].append({"name": "resource_class", "dtype": "string"})
        if name in CLASS_LOOKUPS:
            if "columns" in record:
                record["columns"]["resource_class"] = "resource_class"
            for operation in record["operations"]:
                if operation["operation"] in {"unique", "group_by"}:
                    operation["columns"].append("resource_class")
        if name == "generator_capacity_rows":
            for operation in record["operations"]:
                if operation.get("source") in CLASS_LOOKUPS:
                    operation["on"].append("resource_class")
        if name == "generator_fom_prior_retrofit":
            next(op for op in record["operations"] if op["operation"] == "group_by")["columns"].append(
                "resource_class"
            )
        if name == "generator_fom_costed":
            next(op for op in record["operations"] if op.get("source") == "generator_fom_prior_retrofit")[
                "on"
            ].append("resource_class")
        if name == "emission_rate_rows":
            record["columns"]["resource_class"] = "resource_class"
        if name == "emission_matches":
            next(op for op in record["operations"] if op.get("source") == "generator_emission_owner_rows")[
                "on"
            ].append("resource_class")
        if name == "generator_class_cost_rows":
            record["operations"] = [
                {
                    "operation": "join",
                    "source": "legacy_class_fom",
                    "how": "left",
                    "on": ["technology", "resource_class", "year"],
                    "columns": ["legacy_class_fom"],
                },
                {
                    "operation": "choose",
                    "column": "resource_class",
                    "comparison": "equals",
                    "value": "0",
                    "then": "fom_cost",
                    "otherwise": "legacy_class_fom",
                    "output": "adjusted_fom_cost",
                },
                {
                    "operation": "choose",
                    "column": "capital_cost",
                    "comparison": "is_null",
                    "then": "capital_cost",
                    "otherwise": "capital_cost",
                    "output": "adjusted_capital_cost",
                },
            ]
    return records
