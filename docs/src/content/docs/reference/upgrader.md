---
title: ReEDS input upgrades
---

The parser reads [class-indexed inputs](/r2x-reeds/reference/configuration/)
without modifying the run directory. Neither the parser nor the file upgrader
converts runs that encode resource classes in technology names.

`ReEDSUpgrader` is a separate, explicit file-based API. Its steps can rename,
create or normalize files in the supplied directory, so use a working copy.

`ReEDSVersionDetector.read_version(folder_path: Path)` reads `meta.csv` and uses the
`tag` column when present; missing or empty tags use the legacy marker.
Missing `meta.csv` fails version reading.

`ReEDSUpgrader(path).upgrade(*, current_version=None, target_version=None,
strategy=None, upgrader_context=None, upgrade_type=UpgradeType.FILE)` returns
`Result[Path, Exception]`. It sorts registered steps by priority and name, filters by
upgrade type and version eligibility, and stops on failure. Check the result
before parsing or reusing the directory.

Successful upgrades do not replace validation of required datasets, solve years
or weather years.
