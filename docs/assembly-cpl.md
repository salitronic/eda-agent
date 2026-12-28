# Assembler placement profiles

Use `proj_prepare_assembly_cpl(pick_place_csv, profile_json, output_dir)` or run
`python -m eda_agent.export.assembly_cpl PP.csv profile.json new-directory`.
This processes the native Altium pick-and-place report offline. No board,
library, existing placement file or external account is edited. Supply a
new output directory and keep profiles with the design.

For new Altium parts, choose the [library orientation](footprint-assembly.md)
before deriving placement corrections. Recheck old offsets if library zero changes.

## Example profile

```json
{
  "version": 1,
  "assembler": "Example",
  "file_angles": "component-side-ccw",
  "rules": [
    {"footprint": "QFN", "mpn": "X1", "turn_deg": -90, "offset_mm": [0, 0]}
  ],
  "boards": {
    "PP.csv": {
      "U1": {"role": "place", "side": "Top", "footprint": "QFN", "comment": "Chip", "mpn": "X1"},
      "J2": {"role": "hand", "side": "Bottom", "footprint": "HDR", "comment": "Header"},
      "R3": {"role": "omit", "side": "Top", "footprint": "0603", "comment": "DNS"}
    }
  }
}
```

The expected CSV header is
`Designator,Comment,Layer,Footprint,Center-X(mm),Center-Y(mm),Rotation,Description`.
The original report can have a preamble. Use TopLayer and BottomLayer.
Each listed designator must be accounted for. The profile supplies the
assembly MPN, which can differ from the design part in a reviewed variant.
Reconcile the profile with the BOM each time it changes. The CSV alone
cannot detect changes to a footprint's internal geometry or to the BOM
under an unchanged comment.

A rule belongs to one exact footprint and assembler part number. In case
of a verified exception, give the corresponding place assignment an
`"override": {"turn_deg": 180, "offset_mm": [0, 0]}` instead of relying
on a model rule. Never derive a polarity correction by majority vote.

## Coordinate conventions

Both files use mm. The draft always uses the board's top-view XY origin.
Face coordinates in the review reflect bottom X across the Y axis.
Define the model angle in degrees CCW on the populated face. Start with
Altium's angle on top or 180° minus that angle on bottom, then add
turn_deg. Rotate offset_mm by the resulting face angle. Mirror the
resulting X displacement for the bottom before adding it to the original
centre. offset_mm is measured from the exported centre to the target
centre in the assembler model's zero frame.

For component-side-ccw the draft uses the face angle. For board-top-ccw
it converts bottom angles back using 180° minus the face angle. Determine
the actual import mode with a trial, especially for asymmetric parts on
both sides. A saved viewer position alone does not establish that mode.

## Release check

Review every omitted or hand-fitted part, substitution, nonzero centre
shift and polarity against the BOM, actual pads and package drawing.
Compare the assembler preview with review.csv after the trial. A correct
result may require changing the file angle convention if the importer
mirrors the bottom itself. Always start from the original Altium report.
Do not apply the conversion to an already corrected file.
