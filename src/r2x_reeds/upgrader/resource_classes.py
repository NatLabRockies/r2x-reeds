"""In-memory upgrades for ReEDS resource-class inputs."""

import csv
from pathlib import Path

import h5py
import polars as pl

from r2x_core import DataFile, DataReader, TabularSource
from r2x_core.polars_adapter import PolarsTabularBackend

CLASS_TECHNOLOGY = (
    r"(?i)^(wind-ons|wind-ofs|upv|pvb[123]|csp[1234]|geohydro_allkm|egs_allkm|egs_nearfield)_(\d+)$"
)


def migrate_capacity_source(
    source: TabularSource, /, *, technology_column: str = "i", class_column: str = "c"
) -> TabularSource:
    """Separate class-suffixed technology names in a decoded legacy capacity table."""
    if not isinstance(source.data, (pl.DataFrame, pl.LazyFrame)):
        raise TypeError("Legacy capacity must be a Polars table")
    frame = source.data.lazy().with_columns(
        pl.col(technology_column)
        .str.extract(CLASS_TECHNOLOGY, 1)
        .str.to_lowercase()
        .alias("_class_technology"),
        pl.col(technology_column).str.extract(CLASS_TECHNOLOGY, 2).alias(class_column),
    )
    class_number = pl.col(class_column).cast(pl.Int64)
    missing_class = pl.col(technology_column).str.contains(
        r"(?i)^(wind-ons|wind-ofs|wind-ofs-fixed|wind-ofs-floating|upv|pvb[123]|csp[1234]|geohydro_allkm|egs_allkm|egs_nearfield)$"
    )
    invalid = (
        frame.filter(
            (
                class_number.is_not_null()
                & ((class_number < 1) | ((pl.col("_class_technology") == "wind-ofs") & (class_number > 10)))
            )
            | missing_class
        )
        .select(technology_column)
        .unique()
        .collect()
    )
    if not invalid.is_empty():
        raise ValueError(f"Unsupported resource classes: {invalid[technology_column].to_list()}")
    frame = frame.with_columns(
        pl.when(pl.col("_class_technology") == "wind-ofs")
        .then(
            pl.when(pl.col(class_column).cast(pl.Int64) <= 5)
            .then(pl.lit("wind-ofs-fixed"))
            .otherwise(pl.lit("wind-ofs-floating"))
        )
        .otherwise(pl.coalesce(["_class_technology", technology_column]))
        .alias(technology_column),
        class_number.cast(pl.String).fill_null("0").alias(class_column),
    ).drop("_class_technology")
    return PolarsTabularBackend().source_with_frame(source, frame)


def migrate_renewable_profiles(source: TabularSource, /) -> TabularSource:
    """Convert legacy technology-region headers into technology-class-region headers."""
    if not isinstance(source.data, (pl.DataFrame, pl.LazyFrame)):
        raise TypeError("Legacy renewable profiles must be a Polars table")
    labels = [name for name in source.fields() if "|" in name]
    if not labels:
        return source
    parts = [label.split("|") for label in labels]
    if any(len(part) != 2 or not all(part) for part in parts):
        raise ValueError("Legacy renewable profile headers must contain technology and region")
    technologies = TabularSource(
        pl.DataFrame({"i": [part[0] for part in parts]}).lazy(), PolarsTabularBackend()
    )
    migrated = list(migrate_capacity_source(technologies).iter_rows())
    names = [f"{row['i']}|{row['c']}|{part[1]}" for row, part in zip(migrated, parts, strict=True)]
    seen: dict[str, str] = {}
    for label, name in zip(labels, names, strict=True):
        key = name.casefold()
        if key in seen:
            raise ValueError(f"Legacy renewable profile headers {seen[key]!r} and {label!r} collide")
        seen[key] = label
    frame = source.data.lazy().rename(dict(zip(labels, names, strict=True)))
    return PolarsTabularBackend().source_with_frame(source, frame)


def read_legacy_characteristics(data_file: DataFile, /, *, folder_path: Path) -> TabularSource:
    """Read four-column plant characteristics with an explicit resource-class column."""
    path = data_file.fpath or (folder_path / data_file.relative_fpath if data_file.relative_fpath else None)
    if path is not None and path.is_file():
        with path.open(newline="", encoding="utf-8-sig") as stream:
            header = next(csv.reader(stream), [])
        if len(header) != 4:
            raise ValueError(f"Cannot migrate mixed or malformed plant characteristics in {path}")
    options = dict(data_file.reader.options)
    options["new_columns"] = ["technology", "year", "variable", "fom_cost"]
    legacy_file = data_file.model_copy(
        update={"reader": data_file.reader.model_copy(update={"options": options})}
    )
    source = DataReader().read_data_files([legacy_file], folder_path=folder_path)[data_file.name]
    if not isinstance(source, TabularSource):
        raise TypeError(f"Legacy characteristics source {data_file.name!r} must be tabular")
    return migrate_capacity_source(source, technology_column="technology", class_column="resource_class")


def read_legacy_capacity(data_file: DataFile, /, *, folder_path: Path) -> TabularSource:
    """Read a legacy capacity report into the current core source schema."""
    legacy_groups = {"cap_icvrt": "cap_ivrt", "cap_deg_icvrt": "cap_deg_ivrt"}
    options = dict(data_file.reader.options)
    group = options.get("group_key")
    path = data_file.fpath or (folder_path / data_file.relative_fpath if data_file.relative_fpath else None)
    if isinstance(group, str) and group in legacy_groups:
        if path is not None and path.is_file():
            with h5py.File(path, "r") as bundle:
                if group in bundle:
                    raise ValueError(f"Cannot migrate mixed legacy and current capacity reports: {group}")
        options["group_key"] = legacy_groups[group]
    relative_path = data_file.relative_fpath
    if relative_path is not None:
        path = Path(relative_path)
        if path.stem in legacy_groups:
            if (folder_path / path).is_file():
                raise ValueError(f"Cannot migrate mixed legacy and current capacity reports: {path.name}")
            relative_path = path.with_stem(legacy_groups[path.stem])
    legacy_file = data_file.model_copy(
        update={
            "relative_fpath": relative_path,
            "columns": [column for column in data_file.columns or [] if column.name != "c"],
            "reader": data_file.reader.model_copy(update={"options": options}),
        }
    )
    source = DataReader().read_data_files([legacy_file], folder_path=folder_path)[data_file.name]
    if not isinstance(source, TabularSource):
        raise TypeError(f"Legacy capacity source {data_file.name!r} must be tabular")
    migrated = migrate_capacity_source(source, technology_column="technology", class_column="resource_class")
    if not isinstance(migrated.data, (pl.DataFrame, pl.LazyFrame)):
        raise TypeError("Migrated capacity must be a Polars table")
    keys = ["technology", "resource_class", "vintage", "region", "year"]
    duplicates = migrated.data.lazy().group_by(keys).len().filter(pl.col("len") > 1).head(5).collect()
    if not duplicates.is_empty():
        raise ValueError(f"Legacy capacity contains duplicate class-indexed keys: {duplicates.to_dicts()}")
    return migrated
