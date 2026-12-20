# Use SQLite UTC month boundaries

The Invoice Deletion Ratio uses SQLite's `now` directly, without timezone configuration, to keep the first version simple and preserve the supplied SQL semantics. Month boundaries therefore follow UTC rather than a business-local timezone; changing this later requires a new public API decision because results near month boundaries can differ.
