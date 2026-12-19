# Diagnose mixed Workspace revisions

A multi-part managed component can have parts on different Workspace revisions
while sharing one designator. The collision audit can report those identities
without changing the component or its wiring:

```text
audit(kind="designator_collisions", args={"include_managed_revisions": true})
```

The optional read uses Altium's existing component-property API on loaded source
schematic sheets. Run `proj_load_sheets` first to include every sheet. It does
not use the compiled BOM, which may combine the parts.

The ordinary `checked`, `violations` and `items` fields retain their existing
meaning. The additional `managed_revisions` result contains:

- `checked`: managed part occurrences with a known designator, Workspace GUID,
  item GUID and revision GUID.
- `unchecked`: occurrences with missing identity fields or unannotated managed
  designators. Local library parts with empty GUIDs are ignored.
- `violations` and `items`: groups with the same designator, Workspace and item
  but different revision GUIDs. Each group includes its parts' sheet paths,
  part IDs, Design Item IDs and revision GUIDs. Identity comparison ignores case.
- `complete`: false if no sheets were read, sheets were skipped, identities were
  incomplete, or the bridge reported unknown, failed or unreadable properties.
- `source`: the query's coverage and property diagnostics, without duplicating
  its entire object list.

A failed identity read reports `ok: false` and a reason; it does not erase the
ordinary collision results or report zero revision mismatches as a successful
check. The default call makes no additional identity query. The lint sweep keeps
its current behaviour; this diagnostic is explicitly requested through `audit`.

This identifies conflicting revisions; it does not determine which revision is
latest, prove that matching revisions have identical graphics, or update a
managed component. Different Workspace items sharing a designator remain
ordinary designator collisions, not revision mismatches.

## Live verification

Not yet verified against a live Altium session. On a scratch managed project:

1. Load all sheets and place two parts of the same managed item under one
   designator, using two known revisions and different part IDs.
2. Run the opt-in audit. Check the sheet paths, part IDs and revision GUIDs
   against Altium's Properties panel. Expect one managed-revision finding.
3. Repeat with both parts on the same revision. Expect no revision finding.
4. Repeat with different items sharing a designator. Expect no revision finding
   for that pair; the ordinary collision result is still returned.
5. Unload a sheet, then repeat. Check that the diagnostic reports incomplete
   coverage rather than an all-project clean result.
6. Confirm the audit leaves the design, component identities and modified flags
   unchanged.
