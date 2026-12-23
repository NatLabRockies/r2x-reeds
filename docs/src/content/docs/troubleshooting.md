---
title: Troubleshooting
---

Start from the first exception in the parser or modifier, not a later missing-component error.
The parser does not modify input files. The separate file upgrader can modify them.
The [fixture tutorial](/r2x-reeds/tutorials/parse-run/) is the tested baseline; its counts
and calendar are not acceptance criteria for every ReEDS run.

## Python imports work, but the CLI cannot find `reeds-parser`

Check the two environments separately:

```bash
python -m pip show r2x-reeds r2x-core infrasys
r2x python show
r2x list r2x-reeds
r2x run reeds-parser --help
```

If Python finds the distribution but the CLI inventory lacks `reeds-parser`, it is
usually installed only in the project environment. Install it in the CLI runtime
with `r2x install r2x-reeds`, then repeat the last two commands. Expect the parser
and eight transforms. If Python itself cannot import the package, use the supported
Python 3.11–3.13 environment in [installation](/r2x-reeds/getting-started/installation/)
and run the [import check](/r2x-reeds/getting-started/verify/) there. Record all three
package versions before investigating API drift; upgrading one dependency blindly
can make a saved artifact harder to reproduce.

## A configured output file or HDF5 group is missing

The packaged `file_mapping.json` explicitly reads output groups from
`outputs/outputs.h5`; parser reads do not fall back to `outputs/<dataset>.csv`.
Core selects the reader from the configured file extension, but that does not
select an alternate source. A pipeline dry run cannot establish file or group
availability. From the run root, inspect the mapped file and its configured
reader keys:

```python doctest
>>> from pathlib import Path
>>> root = Path("tutorial-inputs/test_Pacific")  # replace for your run
>>> assert root.is_dir()
>>> assert all((root / name).exists() for name in ("meta.csv", "inputs_case", "outputs"))
>>> assert list((root / "outputs").glob("*"))
```

A failed directory assertion often means the parser was pointed at `outputs/` or an extra enclosing
folder. Pass the root containing `meta.csv`, `inputs_case/` and `outputs/` to
`DataStore(path=run_path)` in the parser's `PluginContext`. Compare the file mapping's
path and HDF5 `group_key`, `data_key` or `columns_key` with the run's actual report.
Restore or regenerate the mapped report from that completed ReEDS run if it is absent
or incomplete. Renaming an unrelated CSV or creating an empty placeholder does not
supply the required schema.

If the run provides CSV outputs, select them with a complete `file_mapping`
asset override. The
[configuration reference](/r2x-reeds/reference/configuration/) shows how to
modify the packaged mapping explicitly. Adjust those paths and reader settings
for the CSV files present in your run. The configured extension selects the
reader, while the mapping selects the source. Rerun the parser alone and inspect
regions, generators and demand before adding modifiers.

Choose the capacity series explicitly with
`ReEDSConfig(generator_capacity_source="degraded")` or
`ReEDSConfig(generator_capacity_source="standard")`. These select
`online_capacity_degraded` (HDF5 group `cap_deg_icvrt`, or legacy
`cap_deg_ivrt`) or `online_capacity` (`cap_icvrt`, or legacy `cap_ivrt`)
respectively. Class-indexed reports require `c`; legacy reports are classless
and are assigned class `0`. Capacity keys must be unique for their schema. A
missing selected source is an input error, not a request to use the other
capacity series. The two series need not have the same MW values.

## `invalid HDF5 signature` or `file signature not found`

The mapped reader rejects an unreadable HDF5 binary, commonly an incomplete
copy or mislabeled file. Check the actual mapped file, not only its extension:

```python doctest
>>> from pathlib import Path
>>> import h5py
>>> path = Path("tutorial-inputs/test_Pacific/inputs_case/load.h5")
>>> assert path.is_file() and path.stat().st_size > 0
>>> assert h5py.is_hdf5(path)
```

This checks the fixture load binary. Replace the path with the reported failing file for your run. A false `h5py.is_hdf5` result means the HDF5 signature is absent. Re-copy or regenerate the binary from
the source run, then require `h5py.is_hdf5(path)` to return `True` and rerun parsing.
A valid signature alone does not prove the required groups exist. A permission
error is a different failure: verify read access to the reported path rather than
replacing good data. Source paths and input constraints are declared in
[file_mapping](/r2x-reeds/reference/configuration/).

## A requested year is absent

A `System` retains one component state per requested solve year. Component
identities include the solve year, so select a year's components through
`System.get_components(..., filter_func=...)`. Profiles retain their solve-year
association as well. The weather calendar still uses `config.primary_weather_year`,
the first configured weather year. To inspect the modeled years through the
current public reader API:

```python doctest
>>> from pathlib import Path
>>> from pydantic import TypeAdapter
>>> from r2x_core import DataFile, DataReader
>>> from r2x_reeds import ReEDSConfig
>>> run_path = Path("tutorial-inputs/test_Pacific")
>>> config = ReEDSConfig(solve_year=2032, weather_year=2012)
>>> files = TypeAdapter(list[DataFile]).validate_json(config.fmap_path.read_bytes())
>>> modeled_years_file = next(item for item in files if item.name == "modeled_years")
>>> source = DataReader().read_data_files([modeled_years_file], folder_path=run_path)["modeled_years"]
>>> assert list(source.iter_rows())
>>> assert config.solve_year == 2032
>>> assert config.primary_weather_year == 2012
```

Choose a solve year shown in that data. The configured `modeled_years` constraint
checks solve-year coverage. Verify that the selected load and renewable sources
contain the requested solve and weather years. Changing the solve year does not
supply missing weather data.

The generated profile calendar does not replace the `hour_map` or `hour_map_myr`
inputs used by representative-period modifiers. Restore a missing or malformed
mapping when a modifier requires it. No synthetic hour-map fallback is supplied.

Rerun parsing, then inspect profile length, initial timestamp and hourly resolution
as in [profile inspection](/r2x-reeds/tutorials/parse-run/#inspect-a-demand-profile).
The Pacific example has 8,760 samples beginning in 2012. Do not relabel source
calendars merely to match that example.

## Modifier succeeds but imports or purchaser loads are absent

Success may be a supported no-op when optional files are omitted. After parsing,
check the actual components rather than relying on the pipeline exit code:

```python doctest
>>> from r2x_reeds import ReEDSGenerator, ReEDSDemand
>>> technologies = {item.technology for item in system.get_components(ReEDSGenerator)}
>>> assert "gas-cc" in technologies
>>> assert any(item.name == "p1_load_2032" for item in system.get_components(ReEDSDemand))
```

Default generator exclusions include `can-imports`, `can-exports`,
`electrolyzer`, `smr` and `smr_ccs`. Import budgets need matching parsed import
generators; Canadian export demand is added to existing regional
`ReEDSDemand` profiles and does not use export generators. Purchaser demand
needs its own production/site inputs. Use the exact configuration
and per-modifier checks in [PCM handoff](/r2x-reeds/how-to/pcm-handoff/), including
its explicit exclusion-list replacement. Never combine modern purchaser hydrogen
and legacy electrolyzer demand for the same load. Verify the added component names,
profile values and MW totals after each selected modifier. Production-only branches
need your real inputs; the public Pacific fixture does not demonstrate every branch.

If a modifier returns `Err`, inspect it immediately:

```python doctest
>>> from r2x_reeds.sysmod.break_gens import BreakGensConfig, break_generators
>>> result = break_generators(system, BreakGensConfig(reference_units="missing-reference.json"))
>>> assert result.is_err()
>>> assert "Reference technologies file not found" in str(result.unwrap_err())
```

Fix the named file/column/calendar against the [transform contract](/r2x-reeds/reference/transforms/),
then rerun from a clean parser checkpoint. Continuing with the previous system hides
failed modifications and can double-apply later changes.

## Startup costs are inflated, or fixed O&M is missing

Inspect a matched technology before and after your modifiers:

```python doctest
>>> from r2x_reeds import ReEDSGenerator
>>> matched = [g for g in system.get_components(ReEDSGenerator) if g.technology == "gas-cc"]
>>> assert matched
>>> assert all(g.capacity > 0 for g in matched)
>>> assert all(g.fom_cost is not None for g in matched)
```

Startup cost stays a **$/MW coefficient** through defaults and splitting. If a
custom step multiplied it by the original block capacity, remove that conversion
and rerun from the parser checkpoint; the target adapter must convert once using
final unit capacity. Verify the coefficient and reconcile removed MW when splitting
small remainders. The [PCM guide](/r2x-reeds/how-to/pcm-handoff/#2-add-operating-defaults-without-rescaling-startup-or-ramp-coefficients)
explains the unit boundary and override behavior.

Current source reads solve-year fixed O&M from `cost_fom` and the operating-cost
input tables. Missing required data raises a dataset error. Published older
versions can differ, so record the installed package and source revision.
Do not treat a missing `fom_cost` as zero. Check mapped reports, selected year and
[configuration](/r2x-reeds/reference/configuration/) before interpreting retirement rankings.

## Ramp rates are missing or unexpected

Inspect the parsed system before applying operating defaults, then compare it
with the system after defaults and generator splitting:

1. Check `inputs_case/ramprate.csv`. Rates are fractions of installed capacity
   **per minute**, not MW/min or fractions/hour. An explicit zero differs from
   a missing rate; neither zero nor a rate greater than one implies a unit error.
2. For upgrades, check the explicit destination in `inputs_case/upgrade_link.csv`
   and any further destination relationships. The resolved destination rate takes
   precedence over the upgraded technology's own entry. Do not infer mappings
   from underscores or similar names.
3. If the relationship is in `inputs_case/upgradelink_water.csv`, check that
   `GSw_WaterMain=1` in `inputs_case/switches.csv`. Otherwise those additional
   relationships are not included. This is a cooling/water switch, not a
   hydropower switch.
   For cooling-qualified thermal/hydro names, also check
   `inputs_case/i_coolingtech_watersource_link.csv` and
   `inputs_case/i_coolingtech_watersource_upgrades_link.csv`; both files are
   required when the switch is on. The destination may itself need a cooling
   mapping before its base ramp rate can be found. Missing resolved rates stay
   `None`, even if the original technology has its own rate.
4. For hydro, check the technology classification. Dispatchable hydro uses
   generic `Hydro`, overriding any specific rate; nondispatchable hydro uses
   only its exact input rate. A missing resolved rate remains `None`.
5. Check `add-pcm-defaults` inputs and `pcm_defaults_override`. With override
   disabled, only null fields are filled; with it enabled, populated source
   rates may be replaced. A remaining `None` is not a zero ramp limit.
6. Confirm splitting preserves the fractional rate. MW/min conversion belongs
   in the target translator and uses final unit capacity exactly once. For
   PLEXOS, `0.05` fraction/min on a 320 MW unit becomes 16 MW/min.

The parser rejects conflicting duplicate rates, ambiguous destinations, cycles,
invalid technology labels, and negative/nonfinite rates. Investigate the named
input or relationship rather than suppressing the error or inserting zero.

Older saved systems may contain capacity-scaled PCM ramp values. Rebuild them
from inputs using the corrected implementation rather than guessing their units.
Record the package versions and source revisions used. The
[PCM handoff guide](/r2x-reeds/how-to/pcm-handoff/#how-the-parser-resolves-ramp-rates)
describes the resolution rules and the distinction between ReEDS reserve
capability and target-model dispatch ramp limits.

## Reload fails, or a loaded component has no expected profile

Use the same package versions that wrote the checkpoint first. A module-import
failure means the loading environment lacks a recorded component class; run the
installation verification there. For storage/profile failures, run
[the saved-system inspection](/r2x-reeds/how-to/inspect-system/) on the original
artifact and on its copied location. Preserve JSON together with its generated
sibling time-series directory, or copy the complete CLI ZIP artifact.

If the original works and the copy fails, recopy the complete artifact. If both
load but the named series is absent, compare the selected modifier, component name
and `list_time_series` output before assuming corruption. Verify counts, values,
start time and resolution after recovery. Do not hand-edit serialized class names
or storage paths. An Infrasys checkpoint still requires a separate target translator
and exporter; it is not native PLEXOS or Sienna input.

## Report a reproducible failure

Include the first full traceback or `unwrap_err()` text, exact command, Python/CLI
and package versions, source revision, solve/weather years, sanitized configuration,
input dataset names and schemas, and whether the public tutorial reproduces it.
For profile issues include length, first/last timestamps, resolution and units;
for modifier issues include before/after counts and capacities. State whether you
used original or upgraded inputs and whether the original checkpoint reloads.
Share a small synthetic or permitted input sample, not licensed/private run data.
[Open an issue](https://github.com/NatLabRockies/r2x-reeds/issues) with expected versus
observed behavior and the smallest failing step.
