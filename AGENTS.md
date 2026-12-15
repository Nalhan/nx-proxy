# Agent Guide for `nx-proxy`

Use this repo to create and edit CAD models inside a running **Siemens NX** session via Python scripts.
**Always prefer the high-level `nx_proxy.cad` library (`from nx_proxy import cad`)**—it creates genuine native NX features (`Sketch`, `Extrude`, `Revolve`, `HolePackage`, `EdgeBlend`, `Chamfer`, `Shell`) in ~10–20 lines and prevents common NXOpen builder/enum mistakes.

---

## 1. Quick Commands

```powershell
python -m nx_proxy status                                   # Check live NX connection
python -m nx_proxy api                                      # Print compact `cad.*` cheat sheet
python -m nx_proxy part                                     # List bodies, features, expressions
python -m nx_proxy inspect-body                             # Print bbox, faces, circular/vertical edges
python -m nx_proxy run --rollback-on-error my_script.py     # Run script safely (auto-undo on error)
python -m nx_proxy screenshot --out view.png                # Capture viewport PNG
python -m nx_proxy undo                                     # Undo last command
```

If `status` returns `CONNECTION_ERROR`, tell the user to run `python -m nx_proxy install` and restart NX (or press `Ctrl+U` in NX and select `nx_plugin\startup\NXProxyHost.dll`).

---

## 2. Rules (Follow Strictly)

1. **Use `from nx_proxy import cad` first.** Only drop down to raw `NXOpen` for advanced features not in `cad` (every `cad.*` helper returns real native `NXOpen` objects so you can mix both freely).
2. **Always run scripts with `--rollback-on-error`** so errors never leave broken geometry behind.
3. **Never guess edge/face coordinates when editing an existing body.** Run `python -m nx_proxy inspect-body` (or `cad.describe_body()`) first to read exact `bbox`, planar face normals/Z-levels, and circular edge `(center, z, radius)`.
4. **If dropping to raw `NXOpen`**, inspect the live class first with `python -m nx_proxy introspect NXOpen.<Class>` and always destroy builders in `finally: builder.Destroy()`.
5. **Do not run `nx-proxy shutdown`** unless the user asks to stop the bridge.

---

## 3. Ready-to-Copy Examples (`cad.*`)

### Example A: Prismatic Flange with Native Counterbores, Keyway, Fillets & Chamfer
```python
from nx_proxy import cad

def main():
    part = cad.new_part("flange", units="mm")
    body = cad.extrude_rect(width=100, height=60, depth=20, centered=True)
    cad.fillet_edges(cad.find_vertical_edges(body, x_abs=50, y_abs=30), radius=6)
    cad.extrude_circle(diameter=40, z=20, depth=15, boolean="unite", target=body)
    cad.counterbore_holes(
        points=cad.rect_pattern_points(dx=76, dy=36, z=20),
        hole_diameter=8.5, cbore_diameter=14, cbore_depth=5,
        start_chamfer=0.5, target=body,
    )
    cad.simple_holes(points=[(0, 0, 35)], diameter=20, start_chamfer=0.5, target=body)
    cad.extrude_rect(
        width=5, height=6, depth=40, x=8, y=-3, z=35,
        centered=False, direction=(0, 0, -1), boolean="subtract", target=body,
    )
    cad.fillet_edges(cad.find_circular_edges(body, z=20, radius=20), radius=3)
    cad.chamfer_edges(cad.find_circular_edges(body, z=35, radius=20), offset=1.5)
    cad.finish_view()
    return {"part": part.Leaf, "bbox": cad.bounding_box(body)}

if __name__ == "__main__":
    main()
```

### Example B: Shelled Enclosure with Countersunk Mounting Tabs & Slots
```python
from nx_proxy import cad

def main():
    part = cad.new_part("enclosure", units="mm")
    body = cad.extrude_rect(width=120, height=80, depth=40, centered=True)
    cad.fillet_edges(cad.find_vertical_edges(body, x_abs=60, y_abs=40), radius=8)
    cad.shell_body(thickness=3.0, open_faces=cad.find_top_faces(body), target=body)
    cad.extrude_rect(width=150, height=30, depth=6, z=0, centered=True, boolean="unite", target=body)
    cad.countersink_holes(
        points=[(-68, 0, 6), (68, 0, 6)],
        hole_diameter=5.5, csink_diameter=10.5, csink_angle=90, target=body,
    )
    cad.extrude_slot(length=60, width=6, depth=10, cx=0, cy=0, z=-2, boolean="subtract", target=body)
    cad.finish_view()
    return {"part": part.Leaf, "bbox": cad.bounding_box(body)}

if __name__ == "__main__":
    main()
```

### Example C: Revolved Pulley / Stepped Shaft with Bolt Circle
```python
from nx_proxy import cad

def main():
    part = cad.new_part("pulley", units="mm")
    profile = [(10, 0), (45, 0), (45, 8), (38, 12), (38, 22), (45, 26), (45, 34), (22, 34), (22, 48), (10, 48)]
    body = cad.revolve_profile(profile, axis_origin=(0, 0, 0), axis_dir=(0, 0, 1))
    cad.simple_holes(points=cad.bolt_circle_points(count=6, pcd=62, z=34), diameter=6.5, start_chamfer=0.5, target=body)
    cad.chamfer_edges(cad.find_circular_edges(body, z=48, radius=22), offset=1.5)
    cad.finish_view()
    return {"part": part.Leaf, "bbox": cad.bounding_box(body)}

if __name__ == "__main__":
    main()
```

---

## 4. `cad.*` Cheat Sheet (Full List via `python -m nx_proxy api`)

- **Part, Color, Mass & Export**: `new_part`, `work_part`, `bodies`, `body`, `set_expression`, `set_color`, `mass_properties`, `finish_view`, `blank_sketches`, `save_part`, `export_step`, `export_stl`
- **Extrude, Revolve, Loft & Tube**: `extrude_rect`, `extrude_circle`, `extrude_polygon`, `extrude_regular_polygon`, `extrude_slot`, `revolve_profile`, `loft_sketches`, `tube`, `create_sketch`, `sketch_rect`, `sketch_circle`, `sketch_polygon`, `sketch_regular_polygon`, `sketch_slot`, `extrude_sketch`
- **Native Holes**: `bolt_circle_points`, `rect_pattern_points`, `simple_holes`, `counterbore_holes`, `countersink_holes`
- **Dress-Up, Patterns, Mirror, Move & Booleans**: `fillet_edges`, `chamfer_edges`, `shell_body`, `offset_faces`, `mirror_body`, `move_body`, `pattern_linear`, `pattern_circular`, `boolean_unite`, `boolean_subtract`, `boolean_intersect`
- **Geometry Finders**: `bounding_box`, `describe_body`, `find_vertical_edges`, `find_horizontal_edges`, `find_circular_edges`, `find_edges_at_z`, `find_edges_on_face`, `find_planar_faces`, `find_cylindrical_faces`, `find_top_faces`, `find_bottom_faces`, `find_side_faces`
