---
title: Prepare ReEDS results for a PCM handoff
---

Choose and verify the source-system modifications needed before handing ReEDS
results to a production-cost-model translator. This guide describes optional
`r2x.transforms` and parser profile adjustments. Successful plugin calls are not
proof of a valid PCM. The new `apply_cf_adjustment`, `apply_ilr_adjustment` and
`scale-distpv-capacity` features require a checkout or release containing them;
do not assume they are included in the published `r2x-reeds` 0.9.3 package.

The [ReEDS model](https://github.com/ReEDS-Model/ReEDS) produces the capacity-expansion runs consumed here. `r2x-reeds` parses those results and applies optional system modifiers; it does not solve the ReEDS model.

Start with the [pip-based Pacific tutorial](/r2x-reeds/tutorials/parse-run/) or your
own completed ReEDS run. Keep original inputs and a parser-only checkpoint for
comparison. Install [r2x-cli](https://github.com/NatLabRockies/r2x-cli#install), then
install the published parser into its managed environment:

```bash
r2x install r2x-reeds
```

Discover the actual installed inventory before copying a pipeline:

```bash
r2x list r2x-reeds
```

For a plugin's current config help, use its entry-point name, for example:

```bash
r2x run add-pcm-defaults --help
```

Python virtual environments and the CLI runtime are separate. Record the package
versions, solve/weather years, selected pipeline and input/policy file revisions
with the saved output. The examples below use one solve year and one weather year.

## Modifier inventory

| Entry point             | Public config / Python module                  | Main effect                                                 |
| ----------------------- | ---------------------------------------------- | ----------------------------------------------------------- |
| `add-pcm-defaults`      | `PCMDefaultsConfig`, `sysmod.pcm_defaults`     | Fill or override generator operating fields                 |
| `break-gens`            | `BreakGensConfig`, `sysmod.break_gens`         | Split aggregated generator blocks                           |
| `scale-distpv-capacity` | `DistPVCapacityConfig`, `sysmod.distpv_capacity` | Adjust only distpv installed capacity to account for lack of distribution losses |
| `add-imports`           | `ImportsConfig`, `sysmod.imports`              | Attach Canadian import energy budgets                       |
| `add-purchaser-load`    | `PurchaserLoadConfig`, `sysmod.purchaser_load` | Explicit hydrogen-production and data-center demand         |
| `add-electrolyzer-load` | `ElectrolyzerConfig`, `sysmod.electrolyzer`    | Legacy fixed electrolyzer load and hydrogen prices          |
| `add-optimal-siting`    | `OptimalSitingConfig`, `sysmod.optimal_siting` | Add loadsite increments to existing electric demand         |
| `add-ccs-credit`        | `CCSCreditConfig`, `sysmod.ccs_credit`         | Apply capture incentives to eligible generators             |
| `add-emission-cap`      | `EmissionCapConfig`, `sysmod.emission_cap`     | Record an annual CO2 limit and optional precombustion rates |

The Python module prefix is `r2x_reeds.`. See [registered entry points](https://github.com/NatLabRockies/r2x-reeds/blob/86db7099fd409cff64f96e51b09a32a010b13cf5/pyproject.toml)
and [public fields/source links](/r2x-reeds/reference/transforms/#configuration-fields-and-source).
Several plugins allow omitted file paths and then return success without changing
anything. `scale-distpv-capacity` instead requires a manual loss or scalars file
and returns an error if neither is supplied. **Operational input requirements
below can be stricter than model-construction requirements.** Check effects, not
just exit status.

## Choose a sequence and avoid double counting

```mermaid
flowchart TD
  P["Parse a working run copy<br/>choose CF and ILR profile adjustments"] --> A["Optional distpv capacity adjustment<br/>leave profiles unchanged"]
  A --> D["PCM defaults<br/>review operating coefficients"]
  D --> B["Split generators<br/>inspect final unit capacities"]
  B --> I["Optional Canadian imports"]
  I --> Q{"Demand representation"}
  Q --> H["Modern purchaser load<br/>hydrogen and/or data-center components"]
  Q --> L["Legacy electrolyzer load<br/>alternative hydrogen representation"]
  H --> S["Optional optimal-siting increments<br/>do not repeat the same data-center load"]
  L --> C["Optional CCS incentive"]
  S --> C
  C --> E["Optional emission cap"]
  E --> V["Inspect, serialize and record provenance"]
  V --> T["Separate target translator and exporter"]
```

This is a defensible preparation order, not a universal requirement. Apply
capacity-dependent defaults before splitting when following this recipe. Apply
incentives and constraints after the fleet representation is settled. Existing
electric demand profiles must be present before optimal siting.

Choose **one representation for the same hydrogen load**: the modern purchaser
modifier or the legacy electrolyzer modifier. Likewise, do not feed the same
`loadsite_op` increments to both purchaser-load data-center creation and optimal
siting unless you have explicitly separated which demand each represents.
Neither pair is a general deduplication mechanism.

## 1. Optional renewable profile and distpv capacity adjustments

Choose these adjustments explicitly for your input data. They are independent,
and neither parser flag changes installed generator capacity:

- `apply_cf_adjustment=True` multiplies each renewable `max_active_power` profile by the capacity-weighted average of `cf_adj_t` across vintages of the same technology, resource class, region and solve year.
- `apply_ilr_adjustment=True` multiplies PV profiles by `inverter_loading_ratio`, sourced from ReEDS `ilr`, to account for DC-based capacity-factor profiles. The current PV selection includes technology names containing `pv`, including `distpv`.
- `scale-distpv-capacity` multiplies only the capacity of generators with technology exactly `distpv` by `1 / (1 - distloss)`. This does **not** change generation profiles for `distpv` generators and is primarily used to avoid errors from generation profiles exceeding capacity after ILR scaling. All time series remain unchanged, including already-scaled `max_active_power`.

Both parser flags default to `False`. Enable them only when the source profiles
do not already contain those adjustments and the required generator values are
available. When both are enabled, both multipliers apply to PV profiles.
`generator_capacity_source` independently selects the capacity basis. See
[configuration](/r2x-reeds/reference/configuration/#renewable-profile-adjustments)
for the dataset mappings and ILR warning behavior.

The distpv transform reads the national loss fraction from the file specified by `scalars_fpath` (should point towards the headerless ReEDS `inputs_case/scalars.csv`, which must contain exactly one `distloss` row). Alternatively, supply `distloss` manually; that value takes precedence, including
zero. The fraction must be finite and in `[0, 1)`. Missing or invalid loss inputs
fail rather than silently skipping the adjustment.

The opt-in `pcm-renewable-adjustments` profile is included in the
[CLI pipeline example below](#a-coherent-cli-pipeline-with-explicit-optional-profiles).
Replace its run path and years with your actual selections. Enable either parser
flag only if its factor is not already present in the source profiles.

Run the capacity transform once after parsing and before target translation.
The renewable-adjustments profile places it before capacity-dependent defaults and splitting
so those steps see the adjusted capacity. If splitting can affect distpv, review
its capacity thresholds and any discarded MW; moving the adjustment across that
step can change the result. Reapplying the transform compounds the adjustment.
Do not multiply the hourly profile by the distribution-loss factor again.

**Check:** compare a parser-only checkpoint with the post-transform system by
generator name. At `distloss=0.05`, each 100 MW distpv generator should become
approximately 105.263 MW, with identical hourly `max_active_power` values and
timestamps. Non-distpv capacities and generator counts should be unchanged.
Check parser profile scaling separately against source CF times capacity and
the enabled CF/ILR multipliers, before applying the capacity-only transform.
See the [transform contract](/r2x-reeds/reference/transforms/#distpv-capacity-transform).

## 2. Add operating defaults without rescaling startup or ramp coefficients

`add-pcm-defaults` accepts `pcm_defaults_dict` or `pcm_defaults_fpath`; the inline
dictionary takes precedence. Lookup tries generator name, then technology, then
category. `pcm_defaults_override=False` fills only missing/null fields; `True`
intentionally replaces existing values. Unknown model fields are not applied,
and an unmatched generator can be skipped.

The packaged `pcm_defaults.json` uses zero additional forced and planned outage
rates for `wind-ofs-fixed` and `wind-ofs-floating`. ReEDS already includes
[wind outages in hourly capacity factors](https://github.com/ReEDS-Model/ReEDS/blob/a6183355699d35b7f8410002d49a034ff516bc36/docs/source/model_documentation.md#L1629).

For the runnable base profile below, create `policy/pcm-defaults.json`:

```bash
mkdir -p policy
```

```json
{
  "gas-cc": { "startup_cost": 50.0 }
}
```

The coefficient **50 dollars/MW is an illustrative policy input**, not a recommended
calibration. The base example explicitly overrides only this field to make its
effect inspectable. For production use reviewed defaults and normally start with
override disabled.

`startup_cost` remains **$/MW** through defaults and generator splitting. Do not
multiply it by the original aggregated capacity. A downstream exporter converts
the coefficient using the final unit capacity; applying that conversion twice
would inflate startup costs. For example, a final 100 MW unit with a 50 $/MW
coefficient corresponds to a 5,000-dollar startup charge, converted once by the
appropriate target layer. Current splitting preserves the coefficient on each new unit.

`ramp_rate` on thermal and hydro generators is a **fraction of installed generator
capacity per minute**, not an absolute MW/min value. Both parsed ReEDS inputs and
PCM defaults retain this representation without capacity or hour/minute scaling.
For example, a default of `0.05` remains `0.05` on a 320 MW generator and on each
split unit. A target translator requiring MW/min multiplies by the final unit
capacity exactly once: a 320 MW unit has a 16 MW/min ramp limit, and a 60 MW
remainder has a 3 MW/min limit. Custom PCM ramp defaults must use fraction/min.

### How the parser resolves ramp rates

The parser reads fractional rates from `inputs_case/ramprate.csv`. Technology
lookup is case-insensitive. For thermal and hydro generators, it applies the
following explicit relationships before PCM defaults:

- **Upgrades:** follow the destination technology in `inputs_case/upgrade_link.csv`,
  including multi-step relationships. The destination's resolved rate takes
  precedence over an entry for the upgraded technology itself. Names containing
  underscores do not imply a relationship.
- **Water-specific upgrades:** also include relationships from
  `inputs_case/upgradelink_water.csv` when `GSw_WaterMain=1` in
  `inputs_case/switches.csv`. This switch controls cooling/water technology
  distinctions, not whether hydropower inherits a rate.
- **Cooling-specific technologies:** when `GSw_WaterMain=1`, both
  `inputs_case/i_coolingtech_watersource_link.csv` and
  `inputs_case/i_coolingtech_watersource_upgrades_link.csv` are required.
  Their explicit relationships map cooling-specific names to base technologies;
  no underscore splitting is used. Upgrade destinations take precedence over
  cooling-base relationships and can themselves resolve through a cooling map.
  For example, `CoalOldUns_r_fsa_coal-CCS_mod_r_fsa` follows its upgrade
  destination `coal-CCS_mod_r_fsa`, then its base `coal-CCS_mod`.
- **Dispatchable hydro:** use the generic `Hydro` rate, even when a
  technology-specific input rate exists. This matches the inspected ReEDS
  assignment to dispatchable hydro; it is not an exact-rate-first fallback.
- **Other technologies:** use their exact input rate. In particular,
  nondispatchable hydro does not inherit generic `Hydro`.

For example, with explicit destination relationships and illustrative input rates:

| Generator technology | Rate source | Result, fraction/min |
| --- | --- | --- |
| `gas-cc_h2-cc` | Explicit destination `h2-cc`, with rate `0.08` | `0.08` |
| `hydED` | Generic `Hydro`, with rate `1.0` | `1.0` |
| `hydND`, with no exact input rate | No generic inheritance | `None` |

An unavailable resolved rate remains `None`, not zero. This includes missing
destination, cooling-base, or generic-hydro rates; the parser does not guess
another rate or fall back to an upgraded/cooling-specific technology's own entry
when its inherited rate is missing.
Explicit zero is a valid rate, and values greater than one are allowed.
Conflicting duplicate rates, ambiguous upgrade destinations or cooling bases,
cyclic relationships (including mixed cooling/upgrade chains), invalid labels,
and negative or nonfinite rates fail explicitly. Identical case-insensitive
duplicate mappings are allowed.

After parsing, `add-pcm-defaults` can fill null `ramp_rate` fields. With
`pcm_defaults_override=False`, populated rates are retained; `True` can
intentionally replace them. Inspect both stages to distinguish inherited source
rates from operating defaults.

ReEDS uses this ramp parameter to limit operating-reserve contributions. A
downstream PLEXOS translator uses it for dispatch ramp limits. Matching the input
parameter does not make those two modeling uses equivalent. Missing-rate policies
in a target translator are separate from parser resolution and PCM defaults.
See [ramp-rate troubleshooting](/r2x-reeds/troubleshooting/#ramp-rates-are-missing-or-unexpected)
for an inspection sequence.

### Compatibility and checks

Earlier versions multiplied PCM ramp defaults by capacity and labeled the model
field fraction/hour. Rebuild affected saved systems from inputs rather than
guessing whether an existing numeric value is fractional or absolute. Downstream
translators must use the fraction/min contract; an hour-based conversion would
make their ramp limits 60 times too small.

**Check:** select matched thermal units and compare `startup_cost` before/after;
then check the coefficient remains 50 after splitting. Review unmatched/missing
fields explicitly. Check that `ramp_rate` remains unchanged by splitting and that
reapplying a ramp default does not compound capacity scaling.

## 3. Disaggregate generator blocks

`break-gens` uses packaged reference sizes when `reference_units=None`; override
with a JSON path or mapping. `break_category="category"` chooses the matching
field. `drop_capacity_threshold=5` discards remainders at or below 5 MW. Set an
explicit threshold and reconcile any removed MW rather than expecting exact
capacity conservation with that option enabled.

`skip_categories`, `include_regions`, `include_generators` and
`include_technologies` restrict eligible units. Multiple include filters use OR,
not AND. This modifier mutates the system and copies relationships and operating
fields to split units. Each child's regular `max_active_power` time series is
scaled by its capacity divided by the original capacity; other regular
`SingleTimeSeries` inputs are copied unchanged. Dropping a remainder also
drops its share of the power profile.

**Check:** record generator counts and total MW before/after, inspect selected
unit capacities and startup coefficients, and account for discarded remainders.
The Pacific baseline with the package's reference sizes has 292 generators before
splitting and 673 afterward; counts are not a validation rule for other cases.

## 4. Add Canadian import energy budgets when applicable

`add-imports` needs `weather_year`, `canada_imports_fpath`,
`canada_szn_frac_fpath` and `hour_map_fpath`. Wide import files also need
`solve_year` and a column named for that year. Inputs must supply regional annual
imports, seasonal fractions and a chronological season mapping. The reader
supports known source aliases such as `*szn`/`frac_weighted` and
`*timestamp`/`actual_period`; compare your schema with the source before use.

It attaches **daily `hydro_budget` in GWh**, not hourly import power in MW.
Daily fractions are normalized, and the annual input is divided by 1000 when
constructing those GWh budgets. Check that the annual input is in the corresponding
MWh basis. `solve_year` is retained as a time-series selection feature when supplied.

The parser excludes `can-imports` by default. Before choosing an imports profile,
retain the other current exclusions but allow imports:

```yaml
excluded_techs: [can-exports, electrolyzer, smr, smr_ccs]
```

This replaces the default exclusion list; it is not an append operation, so every
default you still want must be listed. Keeping `can-exports` in the list prevents
parsing export generators while enabling imports. The modifier cannot attach budgets to import generators that were
never parsed.

**Check:** inspect matched import generators, list their `hydro_budget` series,
confirm daily resolution and reconcile summed GWh with annual MWh divided by 1000. Supply matching series-selection features when querying them. Verify the
season map covers the intended year; a successful no-op is not an import schedule.

`add-exports` adds hourly Canadian exports in MW to each matching region's
existing `ReEDSDemand.max_active_power` profile. It expands the
representative-hour fractions through the hour map, normalizes them for the
selected weather year, then scales them by the region's annual exports for the
selected solve year. The added hourly energy therefore reconciles to the annual
MWh input. A regional demand component with an existing hourly profile is
required; Canadian export generators are not used by this modifier. The
`can-exports` parser exclusion must remain enabled: removing it parses export
generators as supply while `add-exports` also adds the same exports as demand.

An explicit `excluded_techs` list replaces the package defaults rather than
extending them. Omit the key to keep the defaults, or list every exclusion you
need and keep `can-exports` in it, for example:

```yaml
excluded_techs:
  - can-imports
  - can-exports
  - electrolyzer
  - smr
  - smr_ccs
```

## 5. Choose modern purchaser demand

`add-purchaser-load` requires `hour_map_myr_fpath` to do useful work.
`weather_year` defaults to 2012; select `solve_year` when inputs contain several
years. Supply only the applicable optional data:

- `hydrogen_production_capacity_fpath`: `cap` data for electrolyzer, SMR or SMR-CCS components.
- `consume_characteristics_fpath`: electricity-efficiency characteristics used by those consumers.
- `hydrogen_production_load_fpath`: representative-period production load.
- `hydrogen_production_annual_load_fpath`: optional annual targets used to scale production profiles.
- `loadsite_op_fpath`: data-center demand by representative period.

The reader supports these CSV inputs and named groups in ReEDS output HDF5 files;
see [the dedicated purchaser-load guide](/r2x-reeds/how-to/purchaser-load/).
It creates `ReEDSElectrolyzerDemand`, `ReEDSSteamMethaneReformingDemand` and/or
so a separate siting profile cannot add the same data-center demand twice.

## 6. Or choose the legacy electrolyzer representation

`add-electrolyzer-load` is the alternative for legacy fixed-load inputs.
It needs `weather_year` and `hour_map_fpath`. Provide
`electrolyzer_load_fpath` and/or `h2_fuel_price_fpath` for the effects you want.
Normalized load columns are `region,hour,load_MW`. Hydrogen prices use
`region,month,h2_price` with `h2_price` in $/kg. The hour map must join on `hour`.
Do not point this at an arbitrary raw `prod_load.csv` and assume purchaser-load
normalization applies.

When providing hydrogen prices, also set `scalars_fpath` to the case's
`inputs_case/scalars.csv`. The attached `fuel_price` profile is converted to
$/MMBtu.

It creates `ReEDSDemand` named `<region>_electrolyzer` with a `fixed_load` series.
Loads below 1 MW are skipped. Hydrogen price input affects matching hydrogen-fuel
generators. The Python function is historically spelled `add_electrolizer_load`.
The CLI name remains `add-electrolyzer-load`.

**Check:** inspect the new fixed-load profiles, weather-year timestamps and
hydrogen-fuel prices. Use `pcm-legacy` instead of the modern purchaser profile for
the same demand, not in addition to it.

## 7. Add cost-optimal siting increments to existing electric load

`add-optimal-siting` needs `loadsite_op_fpath` and `hour_map_myr_fpath`.
`solve_year` may select one year or a list of years. The modifier filters a
multi-year loadsite file and updates only demand components for those years. A
yearless input is associated with the configured solve year(s), so it does not
bypass explicit owner selection. Source aliases such as `r,allh,t,Value` are
normalized before representative periods expand into sequential hours.

The modifier adds increments to existing `ReEDSDemand` profiles. It does not
create a demand profile when none exists. In `pcm-sited`, purchaser demand
contains hydrogen only; the site increments therefore are not also represented
by purchaser-created data-center components.

**Check:** snapshot the original electric-load series and compare the hourly
difference and annual sum with the chosen loadsite increments. Confirm that
unselected regions/years did not change and that profiles retain compatible
length, timestamp and resolution.

## 8. Apply CCS credit economics to eligible units

`add-ccs-credit` needs all three paths:
`co2_incentive_fpath`, `emission_capture_rate_fpath` and `upgrade_link_fpath`.
Use normalized columns `tech,region,vintage,incentive`,
`tech,region,vintage,capture_rate`, and `from,to,region,vintage`, respectively.
When values vary by solve year, include `t` or `solve_year` in all applicable
sources. Upgrade matching includes year, region and vintage when supplied, and
the modifier selects each matching generator state. Yearless rows represent
shared policy values. Unknown or unmatched technologies can remain unchanged.

The modifier writes `generator.ext["UoS Charge"]` as **negative $/MWh**, computed
from incentive $/ton times capture rate ton/MWh. This is a credit, not a startup
cost or a one-time dollars-per-unit value. Keep the ton convention consistent.

**Check:** inspect the affected units' `UoS Charge` and manually recompute at least
one row. Confirm that your downstream translator/exporter carries this metadata
into the intended target property; preserving an `ext` value alone does not prove
that the PCM consumes it.

## 9. Record annual emission policy

`add-emission-cap` needs existing CO2 supplemental attributes and either an
explicit `emission_cap` or a compatible `co2_cap_fpath`. The file reader expects a
single `value` cell. A raw multi-year ReEDS `co2_cap.csv` with
`*t,tonne_per_year` is not that normalized shape; select the intended year and
supply its value explicitly or prepare a one-row input.

`default_unit="tonne"` is the default. `switches_fpath` and
`emission_rates_fpath` optionally enable precombustion additions; those inputs
must match the helper's expected switch and generator/emission/rate schemas.
Precombustion rows with `t` or `solve_year` apply only to the matching generator
state. Yearless rows are shared across all otherwise matching solve-year states.
Do not blindly pass an unnormalized raw emissions report.

The stored constraint uses a metric scalar of 1000. Changing a unit label is not
a general unit conversion. Inspect the constraint metadata and confirm its
translation to the target emission policy before a PCM solve. Some system
versions store this metadata in `ext`, others through a legacy fallback; do not
assume all target exporters automatically consume it.

**Check:** verify a CO2 attribute exists, inspect the selected cap/year/units and
manually reconcile the target cap and emission-rate basis. An absent cap or CO2
attribute can produce a successful no-op. The fixture's raw cap file is not used
as a normalized one-row policy file in the example below.

## A coherent CLI pipeline with explicit optional profiles

Save the following as `pcm-preparation.yaml` in the tutorial workspace.
`pcm-base` is the executed fixture-supported profile. The other profiles are
**templates requiring the external policy/input files described above**; paths
under `policy/` are normalized inputs you must prepare, not files shipped by pip
or guaranteed by the Pacific fixture. Replace run/year selections for a real case.

```yaml
variables:
  run_dir: tutorial-inputs/test_Pacific
  solve_year: 2032
  weather_year: 2012
pipelines:
  pcm-base:
    - reeds-parser
    - add-pcm-defaults
    - break-gens
  pcm-renewable-adjustments:
    - reeds-parser
    - scale-distpv-capacity
    - add-pcm-defaults
    - break-gens
  pcm-hydrogen:
    - reeds-parser
    - add-pcm-defaults
    - break-gens
    - add-imports
    - add-purchaser-load
    - add-ccs-credit
    - add-emission-cap
  pcm-sited:
    - reeds-parser
    - add-pcm-defaults
    - break-gens
    - add-imports
    - add-purchaser-load
    - add-optimal-siting
    - add-ccs-credit
    - add-emission-cap
  pcm-legacy:
    - reeds-parser
    - add-pcm-defaults
    - break-gens
    - add-imports
    - add-electrolyzer-load
    - add-ccs-credit
    - add-emission-cap
config:
  reeds-parser:
    path: ${run_dir}
    solve_year: ${solve_year}
    weather_year: ${weather_year}
    case_name: pcm-handoff
    apply_cf_adjustment: false
    apply_ilr_adjustment: false
  scale-distpv-capacity:
    scalars_fpath: ${run_dir}/inputs_case/scalars.csv
    # Alternatively, set distloss: 0.05 as a manual override.
  add-pcm-defaults:
    pcm_defaults_fpath: policy/pcm-defaults.json
    pcm_defaults_override: true
  break-gens:
    drop_capacity_threshold: 5
  add-imports:
    solve_year: ${solve_year}
    weather_year: ${weather_year}
    canada_imports_fpath: policy/imports.csv
    canada_szn_frac_fpath: policy/import-season-fractions.csv
    hour_map_fpath: policy/import-hour-map.csv
  add-purchaser-load:
    solve_year: ${solve_year}
    weather_year: ${weather_year}
    hour_map_myr_fpath: policy/hmap_myr.csv
    hydrogen_production_capacity_fpath: policy/hydrogen-capacity.csv
    consume_characteristics_fpath: policy/consume-characteristics.csv
    hydrogen_production_load_fpath: policy/hydrogen-load.csv
    hydrogen_production_annual_load_fpath: policy/hydrogen-annual-load.csv
  add-electrolyzer-load:
    weather_year: ${weather_year}
    hour_map_fpath: policy/legacy-hour-map.csv
    electrolyzer_load_fpath: policy/legacy-electrolyzer-load.csv
    h2_fuel_price_fpath: policy/legacy-hydrogen-prices.csv
    scalars_fpath: ${run_dir}/inputs_case/scalars.csv
  add-optimal-siting:
    solve_year: ${solve_year}
    loadsite_op_fpath: policy/loadsite_op.csv
    hour_map_myr_fpath: policy/hmap_myr.csv
  add-ccs-credit:
    co2_incentive_fpath: policy/ccs-incentives.csv
    emission_capture_rate_fpath: policy/capture-rates.csv
    upgrade_link_fpath: policy/upgrade-links.csv
  add-emission-cap:
    co2_cap_fpath: policy/co2-cap-selected-year.csv
    default_unit: tonne
```

Before an imports profile, add the explicit exclusion-list override described in
step 4 to `config.reeds-parser`. Before a data-center purchaser branch, add its
`loadsite_op_fpath` but remove optimal siting for those same increments. The YAML
never runs modern and legacy hydrogen representations together.

For `pcm-renewable-adjustments`, set `apply_cf_adjustment` and/or `apply_ilr_adjustment` to `true`
only when those profile adjustments are needed. Both remain `false` above to
preserve the baseline parser behavior. The parser configuration is shared by
all profiles in this file: enabling a flag affects every profile using
`reeds-parser`, not just `pcm-renewable-adjustments`. The capacity-only transform
runs only in the renewable-adjustments profile.

List the profiles, then preview only the baseline you have inputs for:

```bash
r2x run pcm-preparation.yaml --list
```

```bash
r2x run pcm-preparation.yaml pcm-base --dry-run
```

Expect `reeds-parser → add-pcm-defaults → break-gens`. Dry run checks pipeline
resolution; it does not prove any external policy file has the correct schema.
Create the output folder and execute that base profile:

```bash
mkdir -p outputs
```

```bash
r2x run pcm-preparation.yaml pcm-base --zip -o outputs/pcm-prepared.zip
```

Select `pcm-renewable-adjustments`, `pcm-hydrogen`, `pcm-sited` or `pcm-legacy`
only after preparing their external files and validating each modifier's effect
on a checkpoint copy.

## Inspect before handing off

After running `pcm-base`, open Python in the tutorial workspace to create a
repeatable inspection script. It checks the documented 50 $/MW example policy.
The CLI supplies its loaded system as `sys`:

```python doctest
>>> from pathlib import Path
>>> inspection = """from r2x_reeds import ReEDSGenerator, ReEDSThermalGenerator, ReEDSDemand
... assert len(list(sys.get_components(ReEDSGenerator))) == 673
... matched = [g for g in sys.get_components(ReEDSThermalGenerator) if g.technology == "gas-cc"]
... assert matched
... assert all(g.startup_cost == 50.0 for g in matched)
... for load in sys.get_components(ReEDSDemand):
...     for profile in sys.list_time_series(load):
...         assert len(profile.data) == 8760
... print("Verified 673 generators, 50 $/MW startup coefficients and hourly profiles")
... """
>>> _ = Path("inspect_pcm.py").write_text(inspection)
```

Leave Python with `exit()`, then run the script through the CLI from the tutorial
workspace in your shell:

```bash
r2x read outputs/pcm-prepared.zip --zip --exec inspect_pcm.py
```

For the baseline fixture, expect `Verified 673 generators, 50 $/MW startup coefficients and hourly profiles`. Record total MW and inspect load lengths/timestamps. The coefficient is
still $/MW on the final units. Your own policy inputs should replace these
fixture-specific assertions. Use [saved-system inspection](/r2x-reeds/how-to/inspect-system/)
for direct Infrasys loading and profile values.

The prepared artifact still contains **ReEDS components**. Handoff to
[r2x-reeds-to-plexos](https://github.com/NatLabRockies/R2X/tree/main/packages/r2x-reeds-to-plexos)
plus [r2x-plexos](https://github.com/NatLabRockies/r2x-plexos), or the
[Sienna translation workflow](https://natlabrockies.github.io/R2X/how-to/reeds-to-sienna/)
with [r2x-sienna](https://github.com/NatLabRockies/r2x-sienna), as appropriate.
Verify target properties, costs, emissions and profile units at that boundary.
A serialized source system is a review checkpoint, not a native PCM export.
Verify policy metadata after reload as well: do not assume a legacy dynamic
constraint attribute survives every serializer; retain the selected policy input
and pass it explicitly to the target workflow when required.

## Tested coverage and limits

The published-package Pacific parse/modifier/reload tutorial, `pcm-base`, its
startup-coefficient inspection, and CLI artifact loading were executed. The
existing modifier tests use purpose-built data, including startup-cost
preservation. They are distinct from an all-modifier
production run. Imports, purchaser/legacy demand, optimal siting, CCS and emission
policy profiles above were **not** run against a complete external production
case; their schemas, optional behavior and units were checked against current
public configs and source. Supply and validate the needed inputs before claiming
a PCM-ready handoff. For failures, use [troubleshooting](/r2x-reeds/troubleshooting/).

The new renewable-adjustment template above has not been executed as part of this
guide's validation. Added distpv capacity tests do not establish a passing runtime
check until they have run successfully in a working development environment.
