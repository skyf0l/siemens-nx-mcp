# Re-checks for a new NX release

Most NX values are read from NX at run time (materials, thread tables, builder defaults) or
resolved by enum member name, so a new release needs no edit. The values below are measured
or bare numbers: NX can change them without an error. Check them on each new release, next
to `python -m nx_mcp.acceptance verify`.

| Value | Where | How to check |
| --- | --- | --- |
| Stress unit of topology results (kPa in mm parts) | `domains/optimization/common.py` `STRESS_UNITS` | Plot the stress contour of a solved study with `nx_set_topology_contour`: its maximum, which NX gives with a unit, must match the reported peak |
| Location scale of topology peaks | `domains/optimization/common.py` `LOCATION_SCALES` | The stress peak of a cantilever lies at its fixed end |
| Thread display of a drawing view (0 to 4) | `domains/drawing/view_settings.py` `THREADS` | Set each value and look at the view: a read-back repeats the number only |
| Rod section of a tube lattice by resolution | `domains/modeling/implicit_tubes.py` `SECTION` | One straight rod per resolution: volume / length against the round section |
| UF face type codes | `kit/select.py` `FACE_*` | `AskFaceType` of a block, cylinder, cone, sphere and torus face |

Rules for new code:

- Catalogue data, defaults and units: read them from NX.
- Options: store the enum member name, never its number.
- Physics and ISO values: constants.
- Anything measured on one release: say so at the constant and add a row here.
