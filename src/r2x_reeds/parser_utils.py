"""Utilities for the parser."""

from __future__ import annotations

import calendar
import importlib
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, cast

import numpy as np
import polars as pl
from loguru import logger
from rust_ok import Err, Ok, Result

from r2x_core import PluginContext, System
from r2x_core.exceptions import ValidationError
from r2x_core.utils import build_component_kwargs
from r2x_reeds.models.components import ReEDSDemand, ReEDSRegion

if TYPE_CHECKING:
    from r2x_core.rules import Rule
    from r2x_reeds.models import ReEDSGenerator, ReEDSHydroGenerator

# Columns that can be aggregated from the model.
AGG_COLUMNS = [
    "fom_cost",
    "heat_rate",
    "forced_outage_rate",
    "planned_outage_rate",
    "maxage_years",
    "fuel_type",
    "fuel_price",
    "vom_price",
    "resource_class",
    "inverter_loading_ratio",
    "capacity_factor_adjustment",
    "max_capacity_factor",
    "supply_curve_cost",
    "transmission_adder",
]


def _build_generator_field_map(row: Mapping[str, Any], system: System) -> dict[str, Any]:
    """Resolve generator fields by translating region names to components."""

    fields = dict(row)
    region_name = row.get("region")

    if isinstance(region_name, str):
        try:
            region_component = system.get_component(ReEDSRegion, name=region_name)
        except Exception:
            region_component = None

        if region_component is not None:
            fields["region"] = region_component

    return fields


def tech_matches_category(tech: str, category_name: str, tech_categories: dict[str, Any]) -> bool:
    """Check if a technology matches a category using prefix or exact matching.

    Parameters
    ----------
    tech : str
        Technology name to check
    category_name : str
        Category name from tech_categories
    defaults : dict
        Defaults dictionary containing tech_categories

    Returns
    -------
    bool
        True if technology matches the category
    """
    if category_name not in tech_categories:
        return False

    category = tech_categories[category_name]
    tech_value = str(tech).casefold()

    if isinstance(category, list):
        normalized = [str(item).casefold() for item in category]
        return tech_value in normalized

    prefixes = [str(prefix).casefold() for prefix in category.get("prefixes", [])]
    exact = [str(item).casefold() for item in category.get("exact", [])]

    if tech_value in exact:
        return True

    return any(tech_value.startswith(prefix) for prefix in prefixes)


def resolve_generator_ramp_rates(
    technologies: Sequence[str],
    ramp_data: pl.DataFrame | None,
    upgrade_links: pl.DataFrame,
    technology_categories: dict[str, Any],
    *,
    cooling_links: pl.DataFrame | None = None,
) -> Result[pl.DataFrame, str]:
    """Resolve ramp rates through upgrade destinations and cooling base technologies."""
    rates: dict[str, float | None] = {}
    destinations: dict[str, str] = {}
    cooling_bases: dict[str, str] = {}

    def label(value: Any, source: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Invalid technology label {value!r} in {source}")
        return value.casefold()

    try:
        if ramp_data is not None:
            for row in ramp_data.iter_rows(named=True):
                technology = label(row["technology"], "ramprate")
                value = row["ramp_rate"]
                if value is not None and (isinstance(value, bool) or not math.isfinite(value) or value < 0.0):
                    raise ValueError(f"Invalid ramp rate {value!r} for {row['technology']!r}")
                if technology in rates and rates[technology] != value:
                    raise ValueError(f"Conflicting ramp rates for {row['technology']!r}")
                rates[technology] = value

        for row in upgrade_links.iter_rows(named=True):
            technology = label(row["technology"], "upgrade links")
            target = label(row["target_technology"], "upgrade links")
            if technology in destinations and destinations[technology] != target:
                raise ValueError(f"Ambiguous upgrade destinations for {row['technology']!r}")
            destinations[technology] = target

        if cooling_links is not None:
            for row in cooling_links.iter_rows(named=True):
                technology = label(row["technology"], "cooling links")
                base = label(row["base_technology"], "cooling links")
                if technology in cooling_bases and cooling_bases[technology] != base:
                    raise ValueError(f"Ambiguous cooling base technologies for {row['technology']!r}")
                cooling_bases[technology] = base

        resolved: dict[str, float | None] = {}
        visiting: list[str] = []

        def resolve(technology: str) -> float | None:
            if technology in resolved:
                return resolved[technology]
            if technology in visiting:
                raise ValueError(f"Cyclic ramp technology mapping: {' -> '.join([*visiting, technology])}")
            visiting.append(technology)
            if technology in destinations:
                value = resolve(destinations[technology])
            elif technology in cooling_bases:
                value = resolve(cooling_bases[technology])
            elif tech_matches_category(technology, "hydro_dispatchable", technology_categories):
                value = rates.get("hydro")
            else:
                value = rates.get(technology)
            visiting.pop()
            resolved[technology] = value
            return value

        for technology in destinations:
            resolve(technology)
        for technology in cooling_bases:
            resolve(technology)

        values: list[float | None] = []
        for original in technologies:
            technology = label(original, "generator datasets")
            if any(
                tech_matches_category(technology, category, technology_categories)
                for category in ("thermal", "hydro")
            ):
                values.append(resolve(technology))
            else:
                values.append(rates.get(technology))
    except ValueError as exc:
        logger.error("Failed to resolve generator ramp rates: {}", exc)
        return Err(str(exc))

    return Ok(
        pl.DataFrame(
            {"technology": list(technologies), "ramp_rate": values},
            schema={"technology": pl.String, "ramp_rate": pl.Float64},
        )
    )


def get_technology_category(
    technology_name: str, technology_categories: dict[str, Any]
) -> Result[str, KeyError]:
    """Get the first matching category for a technology.

    Notes
    -----
    This function preserves the legacy behavior of returning only the first match
    based on the order of ``technology_categories``. Use
    :func:`get_technology_categories` if you need all matches.
    """
    categories_result = get_technology_categories(technology_name, technology_categories)
    if categories_result.is_ok():
        categories = categories_result.unwrap()
        return Ok(categories[0])
    return Err(categories_result.unwrap_err())


def get_technology_categories(
    technology_name: str, technology_categories: dict[str, Any]
) -> Result[list[str], KeyError]:
    """Get all matching categories for a technology.

    Parameters
    ----------
    tech : str
        Technology name
    defaults : dict
        Defaults dictionary containing tech_categories

    Returns
    -------
    Result[list[str], KeyError]
            ``Ok([category_names...])`` if technology is found, or ``Err(KeyError(...)`` if not found.
    """
    matches: list[str] = []
    for category_name in technology_categories:
        category_name_str: str = str(category_name)
        if tech_matches_category(technology_name, category_name_str, technology_categories):
            matches.append(category_name_str)

    if matches:
        return Ok(matches)

    return Err(KeyError(f"Technology {technology_name} does not have category match."))


def monthly_to_hourly_polars(year: int, monthly_profile: list[float]) -> Result[np.ndarray, ValueError]:
    """Convert a 12-element monthly profile into an hourly profile for the given year"""
    if len(monthly_profile) != 12:
        raise ValueError("monthly_profile must have 12 elements")

    hours_per_month = np.array([calendar.monthrange(year, m)[1] * 24 for m in range(1, 13)])
    hourly_profile = np.repeat(monthly_profile, hours_per_month)

    return Ok(hourly_profile)


def merge_lazy_frames(
    left: pl.LazyFrame,
    right: pl.LazyFrame,
    *,
    on: list[str],
    how: Literal["left", "right", "inner", "full", "semi", "anti", "cross"] = "left",
    suffix: str = "_right",
) -> Result[pl.LazyFrame, ValidationError]:
    """Safe wrapper around LazyFrame.join with consistent error reporting."""
    try:
        merged = left.join(right, on=on, how=how, suffix=suffix)
        return Ok(merged)
    except Exception as exc:  # pragma: no cover - defensive
        return Err(ValidationError(f"Failed to merge frames on {on}: {exc}"))


def get_generator_class(
    tech: str,
    technology_categories: dict[str, Any],
    category_class_mapping: Mapping[str, str | type[ReEDSGenerator]],
    models_path: Literal["r2x_reeds.models"] = "r2x_reeds.models",
) -> Result[type[ReEDSGenerator], TypeError]:
    """Determine the appropriate generator class based on technology category using config mapping.

    Parameters
    ----------
    tech : str
        Technology name
    technology_categories : dict[str, Any]
        Technology categories mapping from defaults (for prefix/exact matching)
    category_class_mapping : dict[str, str]
        Mapping from category names to generator class names

    Returns
    -------
    type[ReEDSGenerator]
        The appropriate generator class (Thermal, Variable, Storage, Hydro, or Consuming)
    """
    categories_result = get_technology_categories(tech, technology_categories)

    if categories_result.is_err():
        err = categories_result.unwrap_err()
        return Err(TypeError(str(err)))

    module = importlib.import_module(models_path)
    categories = categories_result.unwrap()

    for category in categories:
        class_or_name = category_class_mapping.get(category)
        if class_or_name is None:
            continue
        # If it's already a type, return it directly
        if isinstance(class_or_name, type):
            return Ok(class_or_name)
        # Otherwise it's a string class name, look it up in the module
        class_name: str = class_or_name
        if model := getattr(module, class_name, None):
            return Ok(model)

    logger.error("Technology model not found for {} on {} (categories: {})", tech, models_path, categories)
    return Err(TypeError(f"Technology model {tech} not found on {models_path} for categories {categories}"))


def validate_class_cost_adjustments(
    classed_builds: pl.DataFrame,
    characteristics: pl.DataFrame,
    /,
    *,
    fom: pl.DataFrame,
    capital: pl.DataFrame,
    vintages: pl.DataFrame | None,
    switches: Mapping[str, str],
) -> Result[None, ValidationError]:
    """Require nonzero ReEDS class deltas, not the sparse report's implicit zeros."""
    classes = ["technology", "resource_class"]

    # ReEDS uses the lowest numbered class with a nonzero cost as the reference.
    costs = (
        characteristics.select(
            pl.col("technology", "variable").str.to_lowercase(),
            pl.col("resource_class"),
            pl.col("year").cast(pl.Int64),
            pl.col("fom_cost").cast(pl.Float64).alias("cost"),
        )
        .filter(pl.col("variable").is_in(["fom", "capcost"]))
        .sort(pl.col("resource_class").cast(pl.Int64))
        .with_columns(
            reference=pl.col("cost")
            .filter(pl.col("cost") != 0)
            .first()
            .over("technology", "variable", "year")
        )
    )
    differs = pl.col("cost") != pl.col("reference")
    needs_delta = (pl.col("cost") != 0) & (pl.col("reference") != 0) & differs
    capital_keys = [*classes, "year"]
    missing = (
        classed_builds.select(capital_keys)
        .unique()
        .join(costs.filter((pl.col("variable") == "capcost") & needs_delta), on=capital_keys, how="semi")
        .join(capital.filter(pl.col("capital_fraction_delta").is_finite()), on=capital_keys, how="anti")
    )
    if not missing.is_empty():
        return Err(ValidationError(f"Missing cost_cap_class_frac_delta for {missing.head(5).to_dicts()}"))

    # FOM compares sums over all years assigned to a new vintage, not the solve year.
    fom_keys = [*classes, "vintage"]
    annual = costs.filter(pl.col("variable") == "fom")
    if "startyear" in switches:
        annual = annual.filter(pl.col("year") >= int(switches["startyear"]))
    if "endyear" in switches:
        annual = annual.filter(pl.col("year") <= int(switches["endyear"]))
    candidates = (
        classed_builds.select(fom_keys)
        .unique()
        .join(fom.filter(pl.col("fom_fraction_delta").is_finite()), on=fom_keys, how="anti")
        .join(annual.filter(differs & (pl.col("cost") != 0).any().over(classes)), on=classes, how="semi")
    )
    if candidates.is_empty():
        return Ok(None)
    if vintages is None:
        return Err(
            ValidationError(
                f"Missing cost_fom_class_frac_delta for {candidates.head(5).to_dicts()}. "
                "Cannot verify a zero adjustment without inputs_case/ivt.csv"
            )
        )
    years = vintages.unpivot(index="technology", variable_name="year", value_name="number").select(
        pl.col("technology").str.to_lowercase(),
        pl.col("year").cast(pl.Int64),
        pl.concat_str(pl.lit("new"), "number").alias("vintage"),
    )
    totals = (
        annual.join(years, on=["technology", "year"])
        .group_by(fom_keys)
        .agg(pl.col("cost", "reference").sum())
    )
    missing = candidates.join(totals, on=fom_keys, how="left").filter(pl.col("cost").is_null() | needs_delta)
    if not missing.is_empty():
        return Err(ValidationError(f"Missing cost_fom_class_frac_delta for {missing.head(5).to_dicts()}"))
    return Ok(None)


def resolve_psh_storage_durations(
    capacity: pl.DataFrame,
    energy: pl.LazyFrame | None,
    reference: pl.LazyFrame | None,
) -> Result[pl.LazyFrame, ValidationError]:
    """Derive hours for included PSH from reported MWh and matching cap_ivrt MW."""
    keys = ["technology", "vintage", "region", "year"]
    missing = {*keys, "capacity"}.difference(capacity.columns)
    if missing:
        return Err(ValidationError(f"PSH online capacity is missing columns: {sorted(missing)}"))
    selected = capacity.select(*keys, "capacity").with_columns(pl.col("year").cast(pl.Int64))
    invalid = selected.filter(
        pl.any_horizontal(pl.col(keys).is_null())
        | ~pl.col("capacity").is_finite()
        | (pl.col("capacity") <= 0)
        | pl.col("capacity").is_null()
    )
    if not invalid.is_empty():
        return Err(ValidationError(f"Invalid PSH online capacity or keys: {invalid.head(10).to_dicts()}"))
    if selected.select(keys).is_duplicated().any():
        return Err(ValidationError(f"Duplicate PSH online capacity keys: {selected.head(10).to_dicts()}"))

    for frame, dataset, value in (
        (energy, "cap_energy_ivrt", "psh_energy_capacity"),
        (reference, "cap_ivrt", "reference_capacity"),
    ):
        if frame is None:
            return Err(
                ValidationError(
                    f"Required PSH dataset '{dataset}' is missing from outputs/outputs.h5 "
                    f"and outputs/{dataset}.csv; no technology-duration fallback is applied"
                )
            )
        missing = {*keys, value}.difference(frame.collect_schema().names())
        if missing:
            return Err(ValidationError(f"PSH dataset '{dataset}' is missing columns: {sorted(missing)}"))
        matched = (
            frame.select(*keys, value)
            .with_columns(pl.col("year").cast(pl.Int64), pl.col(value).cast(pl.Float64, strict=False))
            .join(selected.select(keys).lazy(), on=keys, how="semi")
            .collect()
        )
        duplicates = matched.filter(matched.select(keys).is_duplicated())
        if not duplicates.is_empty():
            return Err(
                ValidationError(f"Duplicate PSH keys in '{dataset}': {duplicates.head(10).to_dicts()}")
            )
        invalid = matched.filter(pl.col(value).is_null() | ~pl.col(value).is_finite() | (pl.col(value) <= 0))
        if not invalid.is_empty():
            return Err(ValidationError(f"Invalid PSH values in '{dataset}': {invalid.head(10).to_dicts()}"))
        selected = selected.join(matched, on=keys, how="left", validate="1:1")
        missing_rows = selected.filter(pl.col(value).is_null())
        if not missing_rows.is_empty():
            return Err(
                ValidationError(
                    f"Missing PSH rows in '{dataset}': {missing_rows.select(keys).head(10).to_dicts()}; "
                    "no technology-duration fallback is applied"
                )
            )

    mismatched = selected.filter(
        (pl.col("capacity") - pl.col("reference_capacity")).abs()
        > (pl.lit(1e-6) + 1e-6 * pl.col("reference_capacity").abs())
    )
    if not mismatched.is_empty():
        return Err(
            ValidationError(
                "PSH selected power does not match the cap_ivrt reference power basis "
                f"(MW, rtol=1e-6, atol=1e-6): {mismatched.head(10).to_dicts()}"
            )
        )
    durations = selected.select(
        *keys, (pl.col("psh_energy_capacity") / pl.col("reference_capacity")).alias("psh_storage_duration")
    )
    invalid = durations.filter(
        ~pl.col("psh_storage_duration").is_finite() | (pl.col("psh_storage_duration") <= 0)
    )
    if not invalid.is_empty():
        return Err(ValidationError(f"Invalid derived PSH duration: {invalid.head(10).to_dicts()}"))
    logger.info(
        "Resolved {} PSH durations from cap_energy_ivrt MWh / cap_ivrt MW; no duration fallback",
        durations.height,
    )
    return Ok(durations.lazy())


def _prepare_generator_dataset(
    capacity_data: pl.LazyFrame | None,
    optional_data: Mapping[str, pl.LazyFrame | None],
    excluded_technologies: list[str],
    technology_categories: dict[str, Any],
) -> Result[pl.DataFrame, ValidationError]:
    """Join all generator data sources and add technology categories.

    Parameters
    ----------
    capacity_data : pl.LazyFrame
        Online capacity data (required). Must have columns: technology, region, capacity
    optional_data : dict[str, pl.LazyFrame | None]
        Dictionary of optional data sources to join (fuel_price, heat_rate, etc.)
    excluded_technologies : list[str]
        Technologies to exclude from output
    technology_categories : dict[str, Any]
        Technology category definitions for classification

    Returns
    -------
    Result[pl.DataFrame, ValidationError]
        Ok(prepared_data) collected DataFrame with categories added, or Err on failure

    Notes
    -----
    - All joins are left joins to preserve capacity data
    - Excluded technologies filtered after all joins
    - Returns collected DataFrame for fail-fast error detection
    """
    if capacity_data is None:
        return Err(ValidationError("No capacity data found"))

    df = capacity_data
    filter_missing_storage_duration = False

    join_overrides: dict[str, list[str]] = {
        "psh_storage_duration": ["technology", "vintage", "region", "year"],
        "storage_duration_out": ["technology", "vintage", "region", "year"],
        "consume_characteristics": ["technology", "year"],
    }

    def _transform_optional(name: str, frame: pl.LazyFrame) -> pl.LazyFrame:
        """Normalize optional data frames before joining."""
        if name == "storage_duration_out":
            # Ensure year is cast to Int64 for join compatibility
            return frame.with_columns(pl.col("year").cast(pl.Int64)).select(
                pl.col("technology"),
                pl.col("vintage"),
                pl.col("region"),
                pl.col("year"),
                pl.col("storage_duration").alias("storage_duration_out_value"),
            )
        if name == "consume_characteristics":
            return frame.filter(pl.col("parameter") == "electricity_efficiency").select(
                pl.col("technology"),
                pl.col("year"),
                pl.col("value").alias("electricity_efficiency"),
            )
        return frame

    for name, next_df in optional_data.items():
        if next_df is None or name in {
            "fom_switches",
            "fom_scalars",
            "fom_unitspec_upgrades",
            "fom_upgrade_characteristics",
        }:
            continue

        if name == "fuel_tech_map":
            try:
                if "technology" not in next_df.collect_schema().names():
                    continue

                join_key = "__technology_join"
                df = df.with_columns(
                    pl.col("technology").str.split("_").list.get(0).str.to_lowercase().alias(join_key)
                )
                mapping = next_df.with_columns(
                    pl.col("technology").str.split("_").list.get(0).str.to_lowercase().alias(join_key)
                ).select(pl.col(join_key), pl.col("fuel_type"))
                df = df.join(mapping, how="left", on=join_key).drop(join_key)
            except Exception as e:
                return Err(ValidationError(f"Failed to join {name} data: {e}"))
            continue

        try:
            if name == "storage_duration_out" and "year" in df.collect_schema().names():
                df = df.with_columns(pl.col("year").cast(pl.Int64))
            transformed = _transform_optional(name, next_df)
            df_cols = set(df.collect_schema().names())
            transformed_cols = set(transformed.collect_schema().names())
            override_keys = join_overrides.get(name)
            if override_keys:
                common_cols = [col for col in override_keys if col in df_cols and col in transformed_cols]
            else:
                common_cols = list(df_cols & transformed_cols)
            if common_cols:
                transformed = transformed.unique(subset=common_cols)
                df = df.join(transformed, how="left", on=common_cols)
                if (
                    name == "storage_duration_out"
                    and "storage_duration_out_value" in df.collect_schema().names()
                ):
                    df = df.with_columns(
                        pl.when(pl.col("storage_duration").is_null())
                        .then(pl.col("storage_duration_out_value"))
                        .otherwise(pl.col("storage_duration"))
                        .alias("storage_duration")
                    ).drop("storage_duration_out_value")
                    filter_missing_storage_duration = True
        except Exception as e:
            return Err(ValidationError(f"Failed to join {name} data: {e}"))

    if "psh_storage_duration" in df.collect_schema().names():
        psh_mask = pl.col("technology").map_elements(
            lambda tech: tech_matches_category(str(tech), "pumped_storage", technology_categories),
            return_dtype=pl.Boolean,
        )
        baseline = (
            pl.col("storage_duration")
            if "storage_duration" in df.collect_schema().names()
            else pl.lit(None, dtype=pl.Float64)
        )
        df = df.with_columns(
            pl.when(psh_mask)
            .then(pl.col("psh_storage_duration"))
            .otherwise(baseline)
            .alias("storage_duration")
        ).drop("psh_storage_duration")

    # Resolve PSH before the existing missing-duration filter can remove storage rows.
    if filter_missing_storage_duration:
        storage_mask = pl.col("technology").map_elements(
            lambda tech: tech_matches_category(str(tech), "storage", technology_categories),
            return_dtype=pl.Boolean,
        )
        df = df.filter(
            ~(storage_mask & (pl.col("storage_duration").is_null() | pl.col("storage_duration").is_nan()))
        )

    if optional_data.get("cost_fom") is not None:
        # Resolve rates before renewable aggregation so capacity * FOM remains annual cost.
        switches_frame = optional_data["fom_switches"]
        scalars = optional_data["fom_scalars"]
        unitspec = optional_data["fom_unitspec_upgrades"]
        characteristics = optional_data["fom_upgrade_characteristics"]
        costs = optional_data["cost_fom"]
        hydro = optional_data["fom_hydro"]
        history = optional_data["fom_hintage"]
        subsets = optional_data["fom_technology_subsets"]
        if any(
            frame is None
            for frame in (switches_frame, scalars, unitspec, characteristics, hydro, history, subsets)
        ):
            return Err(ValidationError("Required fixed O&M sources are unavailable"))
        assert switches_frame is not None and scalars is not None and unitspec is not None
        assert characteristics is not None and costs is not None and hydro is not None
        assert history is not None and subsets is not None
        switches = dict(switches_frame.collect().iter_rows())
        initial = pl.col("vintage").str.starts_with("init")
        upgraded = pl.col("target_technology").is_not_null()
        if switches.get("gsw_upgrades") != "1" and df.filter(upgraded).select(pl.len()).collect().item():
            return Err(ValidationError("Active generator upgrades require GSw_Upgrades=1"))
        df = (
            df.join(
                costs.select(
                    pl.col("technology").alias("target_technology"),
                    "year",
                    pl.col("fom_cost").alias("target_fom"),
                ),
                on=["target_technology", "year"],
                how="left",
            )
            .join(
                characteristics.select(
                    pl.col("technology").alias("target_technology"),
                    pl.col("fom_cost").alias("initial_target_fom"),
                ),
                on="target_technology",
                how="left",
            )
            .join(
                hydro.rename({"technology": "target_technology", "hydro_fom_cost": "target_hydro_fom"}),
                on=["target_technology", "region"],
                how="left",
            )
        )
        target_cost = (
            pl.when(initial)
            .then(pl.col("initial_target_fom") + pl.col("target_hydro_fom").fill_null(0))
            .otherwise(pl.col("target_fom"))
        )
        df = (
            df.with_columns(
                pl.when(pl.col("distpv") == "yes")
                .then(pl.col("hintage_fom_cost"))
                .otherwise(pl.col("fom_cost"))
                .alias("fom_cost")
            )
            .with_columns(
                pl.when(pl.col("hydro_fom_cost").fill_null(0) != 0)
                .then(pl.col("hydro_fom_cost"))
                .otherwise(pl.col("fom_cost"))
                .alias("fom_cost")
            )
            .with_columns(pl.when(upgraded).then(target_cost).otherwise(pl.col("fom_cost")).alias("fom_cost"))
        )
        if switches.get("gsw_upgradefom_nems") == "1":
            source_keys = ["source_technology", "vintage", "region"]
            source_history = history.rename({"technology": "source_technology"})
            eligible = (
                source_history.filter(
                    (pl.col("year") == int(switches["gsw_upgradeyear"])) & (pl.col("hintage_capacity") > 0)
                )
                .select(source_keys)
                .unique()
                .with_columns(pl.lit(True).alias("retrofit_eligible"))
            )
            # Each solve-year row uses the last nonzero prior rate only for eligible units.
            prior = (
                df.select(*source_keys, "year")
                .unique()
                .join(
                    source_history.select(
                        *source_keys,
                        pl.col("year").alias("history_year"),
                        pl.col("ccs_retrofit_fom").alias("prior_retrofit"),
                    ),
                    on=source_keys,
                    how="left",
                )
                .filter((pl.col("history_year") < pl.col("year")) & (pl.col("prior_retrofit") != 0))
                .sort("history_year")
                .group_by(*source_keys, "year")
                .agg(pl.col("prior_retrofit").last())
            )
            df = (
                df.join(
                    source_history.select(
                        *source_keys, "year", pl.col("ccs_retrofit_fom").alias("current_retrofit")
                    ),
                    on=[*source_keys, "year"],
                    how="left",
                )
                .join(eligible, on=source_keys, how="left")
                .join(prior, on=[*source_keys, "year"], how="left")
            )
            retrofit = (
                pl.when(pl.col("current_retrofit").fill_null(0) != 0)
                .then(pl.col("current_retrofit"))
                .when(pl.col("retrofit_eligible"))
                .then(pl.col("prior_retrofit"))
            )
            units = unitspec.collect()["technology"]
            ccs = subsets.filter(pl.col("ccs") == "yes").collect()["technology"]
            df = df.with_columns(
                pl.when(
                    initial
                    & upgraded
                    & pl.col("technology").is_in(units.implode())
                    & pl.col("target_technology").is_in(ccs.implode())
                    & (retrofit.fill_null(0) != 0)
                )
                .then(retrofit)
                .otherwise(pl.col("fom_cost"))
                .alias("fom_cost")
            )
        psh_cost = scalars.collect()["value"][0]
        df = df.with_columns(
            pl.when(pl.col("psh") == "yes")
            .then(pl.lit(psh_cost))
            .otherwise(pl.col("fom_cost"))
            .alias("fom_cost")
        )
        if (
            df.filter((upgraded | (pl.col("distpv") == "yes")) & pl.col("fom_cost").is_null())
            .select(pl.len())
            .collect()
            .item()
        ):
            return Err(ValidationError("Missing fixed O&M for an upgrade target or distributed-PV hintage"))
        # Source flags and intermediate rates do not participate in downstream aggregation.
        df = df.drop(
            [
                column
                for column in df.collect_schema().names()
                if column
                in {
                    "hydro_fom_cost",
                    "hintage_fom_cost",
                    "hintage_capacity",
                    "ccs_retrofit_fom",
                    "psh",
                    "distpv",
                    "ccs",
                    "source_technology",
                    "target_technology",
                    "target_fom",
                    "initial_target_fom",
                    "target_hydro_fom",
                    "current_retrofit",
                    "retrofit_eligible",
                    "prior_retrofit",
                }
            ]
        )

    collected = df.collect()
    df_out = collected.with_columns(pl.col("technology").str.split("_").list.get(0).alias("technology_base"))

    if "fuel_type" not in df_out.columns:
        return Err(ValidationError("Generator fuel_type column is missing from the fuel2tech mapping"))

    def _categories_for_tech(tech: str) -> list[str]:
        """Return category names for a technology, logging misses."""
        result = get_technology_categories(tech, technology_categories)
        if result.is_err():
            logger.debug("Technology {} has no category match: {}", tech, result.err())
            return []
        categories = result.ok()
        return categories if categories is not None else []

    df_out = df_out.with_columns(
        pl.col("technology_base")
        .map_elements(
            _categories_for_tech,
            return_dtype=pl.List(pl.Utf8),
        )
        .alias("categories")
    ).with_columns(pl.col("categories").list.first().alias("category"))

    df_out = df_out.with_columns(
        pl.col("technology")
        .map_elements(
            lambda tech: tech_matches_category(tech, "thermal", technology_categories),
            return_dtype=pl.Boolean,
        )
        .alias("is_thermal")
    )

    df_out = df_out.drop("technology_base")

    df_out = df_out.with_columns(
        pl.when(pl.col("is_thermal") & pl.col("fuel_type").is_null())
        .then(pl.lit("OTHER"))
        .otherwise(pl.col("fuel_type"))
        .alias("fuel_type")
    ).drop("is_thermal")

    if df_out.is_empty():
        return Err(ValidationError("Generator data is empty after joining"))

    if excluded_technologies:
        initial_count = len(df_out)
        df_out = df_out.filter(~pl.col("technology").is_in(excluded_technologies))
        excluded_count = initial_count - len(df_out)
        if excluded_count > 0:
            logger.info("Excluded {} generators with excluded technologies", excluded_count)

    if df_out.is_empty():
        return Err(ValidationError("All generators were excluded"))

    df_out = df_out.with_columns(
        pl.when(pl.col("capacity") < 1e-8).then(0.0).otherwise(pl.col("capacity")).alias("capacity")
    )

    return Ok(df_out)


def aggregate_variable_generators(df: pl.DataFrame) -> pl.DataFrame:
    """Aggregate variable renewable generators by tech-region-category.

    Parameters
    ----------
    df : pl.DataFrame
        Generator data (pre-filtered to variable renewable only)

    Returns
    -------
    pl.DataFrame
        Aggregated data with one row per tech-region-category combination
        - Capacity summed
        - Specific fields use first() (resource_class, fuel_type)
        - Fixed O&M, capacity factor adjustment, and inverter loading ratio (ILR) capacity-weighted, preserving unknown rates
        - Other fields averaged
    """
    first_fields = {"resource_class", "fuel_type"}
    weighted_avg_fields = {"fom_cost", "capacity_factor_adjustment", "inverter_loading_ratio"}
    agg_exprs = [pl.col("capacity").sum()]

    for col in AGG_COLUMNS:
        if col not in df.columns:
            agg_exprs.append(pl.lit(None).alias(col))
        elif col in weighted_avg_fields:
            unknown_adjustment = (pl.col(col).is_null() & (pl.col("capacity") > 0)).any()
            agg_exprs.append(
                pl.when(unknown_adjustment | (pl.col("capacity").sum() <= 0))
                .then(pl.lit(None, dtype=pl.Float64))
                .otherwise((pl.col(col) * pl.col("capacity")).sum() / pl.col("capacity").sum())
                .alias(col)
            )
        elif col in first_fields:
            agg_exprs.append(pl.col(col).first())
        else:
            agg_exprs.append(pl.col(col).mean().alias(col))

    agg_exprs.append(pl.col("categories").first().alias("categories"))

    group_keys = ["technology", "region", "category"]
    return df.group_by(group_keys).agg(agg_exprs)


def calculate_reserve_requirement(
    wind_generators: list[dict],
    solar_generators: list[dict],
    loads: list[dict],
    hourly_time_index: np.ndarray,
    wind_pct: float,
    solar_pct: float,
    load_pct: float,
) -> Result[np.ndarray, ValidationError]:
    """Calculate reserve requirement profile from component data.

    Reserve requirement = (wind_capacity * wind_pct) + (solar_capacity * solar_pct) + (load * load_pct)

    Parameters
    ----------
    wind_generators : list[dict]
        Wind generator data with 'capacity' and 'time_series' keys
    solar_generators : list[dict]
        Solar generator data with 'capacity' and 'time_series' keys
    loads : list[dict]
        Load data with 'time_series' key
    hourly_time_index : np.ndarray
        Hourly time index for sizing
    wind_pct : float
        Wind contribution percentage (0-1)
    solar_pct : float
        Solar contribution percentage (0-1)
    load_pct : float
        Load contribution percentage (0-1)

    Returns
    -------
    Result[np.ndarray, ValidationError]
        Ok(requirement_array) or Err if calculation fails
    """
    try:
        num_hours = len(hourly_time_index)
        requirement = np.zeros(num_hours)

        if wind_pct > 0 and wind_generators:
            for gen in wind_generators:
                ts_data = gen.get("time_series")
                if ts_data is not None:
                    data_len = min(len(ts_data), num_hours)
                    requirement[:data_len] += ts_data[:data_len] * wind_pct

        if solar_pct > 0 and solar_generators:
            solar_active = np.zeros(num_hours)
            total_solar_capacity = sum(gen.get("capacity", 0) for gen in solar_generators)
            for gen in solar_generators:
                ts_data = gen.get("time_series")
                if ts_data is not None:
                    data_len = min(len(ts_data), num_hours)
                    solar_active[:data_len] = np.maximum(
                        solar_active[:data_len], (ts_data[:data_len] > 0).astype(float)
                    )
            requirement += solar_active * total_solar_capacity * solar_pct

        if load_pct > 0 and loads:
            for load in loads:
                ts_data = load.get("time_series")
                if ts_data is not None:
                    data_len = min(len(ts_data), num_hours)
                    requirement[:data_len] += ts_data[:data_len] * load_pct

        if requirement.sum() == 0:
            return Err(ValidationError("Reserve requirement is zero"))

        return Ok(requirement)

    except Exception as e:
        return Err(ValidationError(f"Failed to calculate reserve requirement: {e}"))


def _collect_component_kwargs_from_rule(
    data: pl.DataFrame,
    *,
    rule_provider: Rule | Callable[[Mapping[str, Any]], Result[Rule, ValidationError]],
    parser_context: PluginContext | None,
    row_identifier_getter: Callable[[Mapping[str, Any]], Result[str, Exception]],
) -> Result[list[tuple[str, dict[str, Any]]], ValidationError]:
    """Collect kwargs dictionaries for rule-driven components."""

    errors: list[str] = []
    collected: list[tuple[str, dict[str, Any]]] = []

    for row in data.iter_rows(named=True):
        identifier_result = row_identifier_getter(row)
        identifier_value: str | None
        match identifier_result:
            case Ok(identifier) if identifier:
                identifier_value = identifier
            case Ok(_):
                msg = "Missing identifier value"
                errors.append(msg)
                logger.error("Failed to derive identifier for row: %s", msg)
                continue
            case Err(error):
                errors.append(str(error))
                logger.error("Failed to derive identifier from row: %s", error)
                continue
            case _:
                continue

        if isinstance(rule_provider, type):
            rule_result = Err(ValidationError(f"{identifier_value}: Invalid rule provider type"))
        elif hasattr(rule_provider, "get_target_types"):
            rule_result = Ok(cast("Rule", rule_provider))
        else:
            # Keep this cast annotation as a string to avoid runtime NameError when Rule
            # is only imported under TYPE_CHECKING.
            provider_fn = cast(
                "Callable[[Mapping[str, Any]], Result[Rule, ValidationError]]",
                rule_provider,
            )
            rule_result = provider_fn(row)
        if rule_result.is_err():
            rule_error = rule_result.err()
            errors.append(f"{identifier_value}: {rule_error}")
            logger.error("Failed to resolve rule for {}: {}", identifier_value, rule_error)
            continue
        selected_rule = rule_result.ok()
        if selected_rule is None:
            errors.append(f"{identifier_value}: Rule resolution returned None")
            logger.error("Failed to resolve rule for %s: returned None", identifier_value)
            continue

        if parser_context is None:
            error_msg = "Parser context is required to build component kwargs"
            errors.append(f"{identifier_value}: {error_msg}")
            logger.error("Failed to build kwargs for {}: {}", identifier_value, error_msg)
            continue

        result = build_component_kwargs(row, rule=selected_rule, context=parser_context)
        if result.is_err():
            error_value = result.err()
            errors.append(f"{identifier_value}: {error_value}")
            logger.error("Failed to build kwargs for {}: {}", identifier_value, error_value)
            continue

        component_kwargs = result.ok()
        if component_kwargs is None:
            error_msg = "Empty kwargs result"
            errors.append(f"{identifier_value}: {error_msg}")
            logger.error("Failed to build kwargs for {}: {}", identifier_value, error_msg)
            continue

        collected.append((identifier_value, component_kwargs))

    if errors:
        failure_list = "; ".join(errors)
        return Err(ValidationError(f"Failed to build the following components: {failure_list}"))

    return Ok(collected)


def _resolve_generator_rule_from_row(
    row: Mapping[str, Any],
    technology_categories: dict[str, Any],
    category_class_mapping: Mapping[str, str | type[ReEDSGenerator]],
    rules_by_target: dict[str, list[Rule]],
) -> Result[Rule, ValidationError]:
    """Return the parser rule that matches the generator technology."""

    technology = row.get("technology")
    if technology is None:
        return Err(ValidationError("Generator row missing technology"))

    class_result = get_generator_class(
        str(technology),
        technology_categories,
        category_class_mapping,
    )
    if class_result.is_err():
        return Err(ValidationError(f"Generator {technology} class lookup failed: {class_result.err()}"))

    generator_class = class_result.ok()
    if generator_class is None:
        return Err(ValidationError(f"Generator class not resolved for {technology}"))

    rules = rules_by_target.get(generator_class.__name__, [])
    if not rules:
        return Err(ValidationError(f"No parser rule found for {generator_class.__name__}"))

    return Ok(rules[0])


def prepare_generator_inputs(
    capacity_data: pl.LazyFrame | None,
    optional_data: Mapping[str, pl.LazyFrame | None],
    excluded_technologies: list[str],
    technology_categories: dict[str, Any],
    *,
    variable_categories: list[str] | None = None,
) -> Result[tuple[pl.DataFrame, pl.DataFrame], ValidationError]:
    """Prepare cached generator datasets separated into variable renewables and others."""

    variable_categories = variable_categories or ["wind", "solar"]
    base_result = _prepare_generator_dataset(
        capacity_data=capacity_data,
        optional_data=optional_data,
        excluded_technologies=excluded_technologies,
        technology_categories=technology_categories,
    )
    if base_result.is_err():
        return Err(base_result.err() or ValidationError("Unknown error preparing generator data"))

    df = base_result.ok()
    if df is None:
        return Err(ValidationError("Generator dataset preparation returned no data"))

    mask = None
    for category in variable_categories:
        contains_expr = pl.col("categories").list.contains(category)
        mask = contains_expr if mask is None else mask | contains_expr

    mask_expr = mask if mask is not None else pl.lit(False)

    variable_df = df.filter(mask_expr)
    non_variable_df = df.filter(~mask_expr)

    if variable_df.is_empty():
        aggregated_variable_df = variable_df.with_columns(pl.lit(False).alias("is_aggregated"))
    else:
        aggregated_variable_df = aggregate_variable_generators(variable_df).with_columns(
            pl.lit(True).alias("is_aggregated")
        )

    if "is_aggregated" not in non_variable_df.columns:
        non_variable_df = non_variable_df.with_columns(pl.lit(False).alias("is_aggregated"))

    return Ok((aggregated_variable_df, non_variable_df))


def get_rules_by_target(rules: list[Any]) -> Result[dict[str, list[Rule]], ValidationError]:
    """Group parser rules by their target component types."""

    from collections import defaultdict

    rules_by_target: defaultdict[Any, list[Rule]] = defaultdict(list)
    for rule in rules:
        typed_rule = cast("Rule", rule)
        for target_type in typed_rule.get_target_types():
            rules_by_target[target_type].append(typed_rule)
    return Ok(rules_by_target)


def get_rule_for_target(
    rules_by_target: dict[str, list[Rule]],
    *,
    target_type: str,
    name: str | None = None,
) -> Result[Rule, ValidationError]:
    """Retrieve a rule for a specific target type, optionally filtering by name."""
    candidates = rules_by_target.get(target_type, [])
    if not candidates:
        return Err(ValidationError(f"No parser rule found for {target_type}"))

    if name is not None:
        for rule in candidates:
            if rule.name == name:
                return Ok(rule)

    return Ok(candidates[0])


def filter_generators_by_transmission_region(
    generators: Iterable[ReEDSGenerator],
    *,
    region_name: str,
    category_filter: str | None = None,
    tech_categories: dict[str, Any] | None = None,
) -> list[ReEDSGenerator]:
    """Filter generators to those in a transmission region."""
    result = []
    for gen in generators:
        if not gen.region:
            continue
        if gen.region.transmission_region != region_name:
            continue
        if category_filter is not None:
            if tech_categories is None:
                continue
            if not tech_matches_category(gen.technology, category_filter, tech_categories):
                continue
        result.append(gen)
    return result


def filter_loads_by_transmission_region(
    loads: Iterable[ReEDSDemand],
    *,
    region_name: str,
) -> list[ReEDSDemand]:
    """Filter demand components to those in a transmission region."""
    return [load for load in loads if load.region and load.region.transmission_region == region_name]


def filter_generators_by_category(
    generators: Iterable[ReEDSGenerator],
    *,
    category: str,
    tech_categories: dict[str, Any],
) -> list[ReEDSGenerator]:
    """Filter generators matching a technology category."""
    return [gen for gen in generators if tech_matches_category(gen.technology, category, tech_categories)]


def build_generator_emission_lookup(
    generators: Iterable[ReEDSGenerator],
) -> dict[tuple[str | None, str, str], list[str]]:
    """Create lookup from (technology, region, vintage) to generator names."""
    lookup: dict[tuple[str | None, str, str], list[str]] = {}
    for gen in generators:
        vintage_key = gen.vintage or "__missing_vintage__"
        key = (gen.technology, gen.region.name, vintage_key)
        lookup.setdefault(key, []).append(gen.name)
    return lookup


def match_emission_rows_to_generators(
    emission_df: pl.DataFrame,
    *,
    generator_lookup: Mapping[tuple[Any, str, str], Sequence[str]],
) -> pl.DataFrame:
    """Match emission rows to generators using the lookup."""
    emission_df = emission_df.with_columns(
        pl.col("vintage").fill_null("__missing_vintage__").alias("vintage_key")
    )

    matched_rows: list[dict[str, Any]] = []
    for row in emission_df.iter_rows(named=True):
        technology = row.get("technology")
        region = row.get("region")
        vintage_key = row.get("vintage_key")
        if region is None or vintage_key is None:
            continue
        key: tuple[str | None, str, str] = (technology, str(region), str(vintage_key))
        generator_names = generator_lookup.get(key)
        if not generator_names:
            continue
        row_data = dict(row)
        row_data["name"] = generator_names[0]
        matched_rows.append(row_data)

    if not matched_rows:
        return pl.DataFrame()

    return pl.DataFrame(matched_rows).drop("vintage_key")


def build_year_month_calendar_df(years: list[int]) -> pl.DataFrame:
    """Build DataFrame with calendar info for year-month combinations."""
    if not years:
        return pl.DataFrame(
            schema={
                "year": pl.Int64,
                "month_num": pl.Int64,
                "days_in_month": pl.Int64,
                "hours_in_month": pl.Int64,
            }
        )

    return pl.DataFrame(
        {
            "year": [y for y in years for _ in range(1, 13)],
            "month_num": [m for _ in years for m in range(1, 13)],
            "days_in_month": [calendar.monthrange(y, m)[1] for y in years for m in range(1, 13)],
            "hours_in_month": [calendar.monthrange(y, m)[1] * 24 for y in years for m in range(1, 13)],
        }
    )


def calculate_hydro_profiles_for_generator(
    generator: ReEDSHydroGenerator,
    *,
    hydro_data: pl.DataFrame,
    solve_years: list[int],
    weather_year: int,
    hydro_capacity_adjustment: pl.DataFrame | None = None,
) -> list:
    """Calculate hydro availability profiles for a generator across solve years."""
    from r2x_reeds.parser_types import HydroProfileResult

    results: list[HydroProfileResult] = []

    tech_region_filter = (pl.col("technology") == generator.technology) & (
        pl.col("region").str.to_uppercase() == generator.region.name.upper()
    )
    if generator.vintage:
        tech_region_filter = tech_region_filter & (pl.col("vintage") == generator.vintage)

    filtered_data = hydro_data.filter(tech_region_filter)
    if filtered_data.is_empty():
        return results

    for year in solve_years:
        year_data = filtered_data.filter(pl.col("year") == year)
        if year_data.height != 12:
            logger.warning(
                "Skipping hydro profile for {} in {} because monthly profile length {}",
                generator.name,
                year,
                year_data.height,
            )
            continue

        year_data = year_data.sort("month_num")
        monthly_profile = year_data["hydro_cf"].to_list()

        if any(value is None for value in monthly_profile):
            continue

        if generator.is_dispatchable:
            profiles = [("hydro_budget", monthly_profile)]
        else:
            profiles = [("max_active_power", [generator.capacity * cf for cf in monthly_profile])]

        if generator.is_dispatchable and hydro_capacity_adjustment is not None:
            capacity_adjustment = hydro_capacity_adjustment.filter(
                (pl.col("technology") == generator.technology)
                & (pl.col("region").str.to_uppercase() == generator.region.name.upper())
            ).sort("month_num")
            monthly_adjustment = capacity_adjustment["capacity_adjustment"].to_list()
            if len(monthly_adjustment) == 12 and not any(value is None for value in monthly_adjustment):
                profiles.append(
                    (
                        "max_active_power",
                        [generator.capacity * adjustment for adjustment in monthly_adjustment],
                    )
                )

        for name, profile in profiles:
            hourly_result = monthly_to_hourly_polars(weather_year, profile)
            if hourly_result.is_err():
                logger.warning(
                    "Skipping hydro profile for {} in {}: {}",
                    generator.name,
                    year,
                    hourly_result.err(),
                )
                continue

            profile_array = np.asarray(hourly_result.ok(), dtype=np.float64)
            results.append(HydroProfileResult(year=year, name=name, data=profile_array))

    return results


def expand_loadsite_hourly(
    loadsite_data: pl.DataFrame,
    hour_map_myr: pl.DataFrame,
) -> Result[pl.DataFrame, ValidationError]:
    """Expand loadsite representative-period data to 8760-hour profiles per region.

    Parameters
    ----------
    loadsite_data : pl.DataFrame
        Loadsite data pre-filtered to a single solve year.
        Must have columns: region, hour_period, value
    hour_map_myr : pl.DataFrame
        Mapping from sequential year-hours to representative period keys.
        Must have columns: sequential_hour, hour_period

    Returns
    -------
    Result[pl.DataFrame, ValidationError]
        Ok(DataFrame) with columns: sequential_hour, region, value —
        8760 rows per region sorted by sequential_hour, or Err on failure.
    """
    if loadsite_data.is_empty():
        return Err(ValidationError("Loadsite data is empty after year filtering"))

    required_loadsite_cols = {"region", "hour_period", "value"}
    missing_loadsite_cols = required_loadsite_cols - set(loadsite_data.columns)
    if missing_loadsite_cols:
        return Err(ValidationError(f"Missing required loadsite columns: {sorted(missing_loadsite_cols)}"))

    required_hour_map_cols = {"sequential_hour", "hour_period"}
    missing_hour_map_cols = required_hour_map_cols - set(hour_map_myr.columns)
    if missing_hour_map_cols:
        return Err(ValidationError(f"Missing required hour_map_myr columns: {sorted(missing_hour_map_cols)}"))

    # Coerce nulls (from 'Eps' replacement) to 0.0 and ensure float
    loadsite_data = loadsite_data.with_columns(pl.col("value").fill_null(0.0).cast(pl.Float64).round(5))

    # Build a complete 8760xn_regions template via cross join,
    # then left-join loadsite values so missing hours default to 0.
    regions_df = pl.DataFrame({"region": loadsite_data["region"].unique().sort()})
    hour_region = hour_map_myr.select("sequential_hour", "hour_period").join(regions_df, how="cross")
    expanded = (
        hour_region.join(
            loadsite_data.select("region", "hour_period", "value"),
            on=["region", "hour_period"],
            how="left",
        )
        .with_columns(pl.col("value").fill_null(0.0))
        .sort(["region", "sequential_hour"])
        .select("sequential_hour", "region", "value")
    )
    expected_rows = hour_region.height
    if expanded.height != expected_rows:
        return Err(
            ValidationError(
                "Expanded loadsite rows mismatch expected size: "
                f"expected={expected_rows}, got={expanded.height}"
            )
        )
    return Ok(expanded)
