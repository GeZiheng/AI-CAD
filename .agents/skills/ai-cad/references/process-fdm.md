# FDM 3D Printing Design Constraints (Load Only When FDM Is Requested)

- Maintain minimum wall thickness `>= 1.2 mm` (at least 3 perimeters on a 0.4 mm nozzle).
- Avoid unsupported horizontal overhangs `> 45 deg`; use `45 deg` chamfers, gussets, or teardrop horizontal holes when build orientation is `+Z`.
- Keep small clearance holes slightly oversized (`+0.2..0.4 mm`) only if the user asks for print-fit tolerances.
