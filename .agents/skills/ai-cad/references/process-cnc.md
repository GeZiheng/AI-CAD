# CNC Milling Design Constraints (Load Only When CNC Is Requested)

- Keep internal vertical pocket/wall-to-wall corners `>=` target end-mill radius (e.g. `R1.5 mm` for Ø3 mm cutter, `R3.0 mm` for Ø6 mm cutter) unless floor-to-wall roots are intentionally left sharp.
- Keep minimum wall thickness `>= 1.0 mm` (aluminum) / `0.8 mm` (steel).
- Avoid deep narrow pockets with depth `> 4x` corner tool diameter.
- Leave flat tool-access clearance around counterbores, bosses, and mounting holes so cutters/fasteners do not collide with gussets or walls.
