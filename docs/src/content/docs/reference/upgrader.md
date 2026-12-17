---
title: ReEDS input upgrades
---

The parser reads older inputs without modifying the run directory. Legacy
capacity reports, renewable profile labels and plant characteristics are
normalized to class-indexed sources in memory before table assembly. Earlier
hour-map locations, transmission CSVs and unit-specific upgrade sets are also
read without moving or rewriting the files.

Legacy class-specific fixed O&M, capital costs and operating inputs remain
keyed by resource class. Offshore classes 1 through 5 become `wind-ofs-fixed`
and classes 6 through 10 become `wind-ofs-floating`. Unsupported offshore
classes in capacity reports, profile headers or plant characteristics are
rejected. Unsupported offshore classes in auxiliary technology lookups are
omitted with a warning after capacity validation. Mixed legacy and current
capacity reports are rejected. Class-specific legacy upgrade links, hintage
records and fuel mappings are rejected because their joins cannot be converted
safely by the current table model.

`ReEDSUpgrader` is a separate, explicit file-based API. Its steps can rename,
create or normalize files in the supplied directory, so use a working copy.
It does not perform the parser's in-memory class migration.

`ReEDSVersionDetector.read_version(folder_path: Path)` reads `meta.csv` and uses the
`tag` column when present; missing or empty tags use the legacy marker.
Missing `meta.csv` fails version reading.

`ReEDSUpgrader(path).upgrade(*, current_version=None, target_version=None,
strategy=None, upgrader_context=None, upgrade_type=UpgradeType.FILE)` returns
`Result[Path, Exception]`. It sorts registered steps by priority and name, filters by
upgrade type and version eligibility, and stops on failure. Check the result
before parsing or reusing the directory.

The parser detects the resource format from literal paths for the configured
standard and degraded capacity reports. Glob-based capacity mappings are not
migrated. It does not use `target_version` to select the in-memory
format. The explicit file upgrader uses its version arguments to select steps.
Successful upgrades do not replace validation of required datasets, solve years
or weather years.
