# Agent Guide for `nx-proxy`

Use this repository to execute Python **NXOpen** scripts inside a running **Siemens NX** session. Do **not** use MCP—write normal `.py` files and run them through the CLI.

---

## 1. Check Connection First

Before running any CAD script, verify NX is reachable:

```powershell
python -m nx_proxy status
```

- If `ok` is `true` and `nx_available` is `true`, you are connected to a live NX session.
- Check what parts are currently open:

```powershell
python -m nx_proxy session
python -m nx_proxy part --detail full
```

- If connection fails (`CONNECTION_ERROR`), tell the user to run `python -m nx_proxy install` and restart Siemens NX (or press `Ctrl+U` in NX and select `nx_plugin\startup\NXProxyHost.dll`).

---

## 2. Standard Modeling Workflow (Follow Strictly)

1. **Inspect before guessing**: Never guess NXOpen builder property names, enum names, or method signatures—different NX versions (2007 vs 2412) have exact names. Query the live NX session directly:
   ```powershell
   python -m nx_proxy introspect NXOpen.Features.HolePackageBuilder
   python -m nx_proxy exec "import NXOpen; [x for x in dir(NXOpen.Features.ExtrudeBuilder) if not x.startswith('_')]"
   ```
2. **Write a standalone `.py` script file** with a `def main():` function and `if __name__ == "__main__": main()`. Return a small JSON-serializable summary dict from `main()`.
3. **Execute with `--rollback-on-error`** so a failed script never leaves half-built geometry behind:
   ```powershell
   python -m nx_proxy run --rollback-on-error path/to/my_script.py
   ```
4. **Always destroy builders in `finally:`** (e.g. `try: ... feat = builder.Commit() finally: builder.Destroy()`).
5. **Verify the result**:
   - Check feature/body counts and expressions:
     ```powershell
     python -m nx_proxy part
     ```
   - Export a viewport image to visually inspect geometry (if you can view images):
     ```powershell
     python -m nx_proxy screenshot --out viewport.png
     ```
6. **Undo if needed**:
   ```powershell
   python -m nx_proxy undo
   ```

---

## 3. Verified Native NXOpen Patterns (Prefer Over Primitives)

Use native parametric NX features (`Sketch`, `Extrude`, `HolePackage`, `EdgeBlend`, `Chamfer`) instead of crude primitive blocks/cylinders whenever possible. See [examples/create_native_flange.py](examples/create_native_flange.py) for a complete working example.

### Create a new millimeter part and enter Modeling
```python
import os, time, NXOpen

session = NXOpen.Session.GetSession()
part_path = os.path.join(os.environ.get("TEMP", os.getcwd()), f"part_{int(time.time())}.prt")
work_part = session.Parts.NewDisplay(part_path, NXOpen.Part.Units.Millimeters)
session.Parts.SetWork(work_part)
session.ApplicationSwitchImmediate("UG_APP_MODELING")
```

### Create a Sketch on an XY plane at `z = z_height`
Use `CreateSimpleSketchInPlaceBuilder()` (more reliable across NX versions than `CreateSketchInPlaceBuilder2`):
```python
xform = work_part.Xforms.CreateXform(
    NXOpen.Point3d(0.0, 0.0, z_height),
    NXOpen.Vector3d(1.0, 0.0, 0.0),
    NXOpen.Vector3d(0.0, 1.0, 0.0),
    NXOpen.SmartObject.UpdateOption.WithinModeling,
    1.0,
)
csys = work_part.CoordinateSystems.CreateCoordinateSystem(
    xform, NXOpen.SmartObject.UpdateOption.WithinModeling
)
sk_builder = work_part.Sketches.CreateSimpleSketchInPlaceBuilder()
try:
    sk_builder.UseWorkPartOrigin = False
    sk_builder.CoordinateSystem = csys
    sketch = sk_builder.Commit()
finally:
    sk_builder.Destroy()

sketch.Activate(NXOpen.Sketch.ViewReorient.FalseValue)
try:
    # Add curves with work_part.Curves.CreateLine / CreateArc and sketch.AddGeometry(...)
    sketch.Update()
finally:
    sketch.Deactivate(NXOpen.Sketch.ViewReorient.FalseValue, NXOpen.Sketch.UpdateLevel.Model)
```

### Native Counterbored Holes (`HolePackageBuilder`)
```python
pts = [work_part.Points.CreatePoint(NXOpen.Point3d(x, y, 20.0)) for x, y in coords]
hb = work_part.Features.CreateHolePackageBuilder(NXOpen.Features.HolePackage.Null)
try:
    hb.Tolerance = 0.001
    hb.Type = NXOpen.Features.HolePackageBuilder.Types.GeneralHole
    hb.GeneralHoleForm = NXOpen.Features.HolePackageBuilder.HoleForms.Counterbored
    hb.GeneralCounterboreDiameter.RightHandSide = "14.0"
    hb.GeneralCounterboreDepth.RightHandSide = "5.0"
    hb.GeneralCounterboreHoleDiameter.RightHandSide = "8.5"
    hb.HoleDepthLimitOption = NXOpen.Features.HolePackageBuilder.HoleDepthLimitOptions.ThroughBody
    hb.CustomStartChamferEnabled = True
    hb.CustomStartChamferOffset.RightHandSide = "0.5"
    hb.CustomStartChamferAngle.RightHandSide = "45"
    hb.BooleanOperation.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract
    hb.BooleanOperation.SetTargetBodies([target_body])
    hb.ProjectionDirection.ProjectDirectionMethod = (
        NXOpen.GeometricUtilities.ProjectionOptions.DirectionType.Vector
    )
    hb.ProjectionDirection.ProjectVector = work_part.Directions.CreateDirection(
        NXOpen.Point3d(0.0, 0.0, 20.0),
        NXOpen.Vector3d(0.0, 0.0, -1.0),
        NXOpen.SmartObject.UpdateOption.WithinModeling,
    )
    hb.HolePosition.SetAllowedEntityTypes(NXOpen.Section.AllowTypes.OnlyPoints)
    for pt in pts:
        hb.HolePosition.AddSmartPoint(pt, 0.001)
    hb.Commit()
finally:
    hb.Destroy()
```

### Native Edge Blend & Chamfer
```python
# Edge Blend (fillet)
eb = work_part.Features.CreateEdgeBlendBuilder(NXOpen.Features.Feature.Null)
try:
    sc = work_part.ScCollectors.CreateCollector()
    sc.ReplaceRules([work_part.ScRuleFactory.CreateRuleEdgeDumb(edges)], False)
    eb.AddChainset(sc, "3.0")
    eb.Commit()
finally:
    eb.Destroy()

# Chamfer
ch = work_part.Features.CreateChamferBuilder(NXOpen.Features.Chamfer.Null)
try:
    ch.Option = NXOpen.Features.ChamferBuilder.ChamferOption.SymmetricOffsets
    ch.Method = NXOpen.Features.ChamferBuilder.OffsetMethod.EdgesAlongFaces
    ch.FirstOffset = "1.5"
    sc = work_part.ScCollectors.CreateCollector()
    sc.ReplaceRules([work_part.ScRuleFactory.CreateRuleEdgeDumb(edges)], False)
    ch.SmartCollector = sc
    ch.Commit()
finally:
    ch.Destroy()
```

### Frame Isometric View & Blank Construction Sketches
```python
sketches = list(work_part.Sketches)
if sketches:
    session.DisplayManager.BlankObjects(sketches)
work_part.ModelingViews.WorkView.Orient(
    NXOpen.View.Canned.Isometric,
    NXOpen.View.ScaleAdjustment.Fit,
)
```

---

## 4. Common Pitfalls to Avoid

- **`BlockFeatureBuilder` subtract**: If subtracting a block from an existing body, create the tool body with `Create` and subtract explicitly with `CreateBooleanBuilderUsingCollector` (or use `Sketch` + `Extrude` with `BooleanType.Subtract`, which is cleaner).
- **`NX_UI_BUSY`**: If NX returns `NX_UI_BUSY`, the user has a dialog open in NX. Ask them to close/finish the dialog and retry.
- **Do not leave broken empty parts open**: Use `--rollback-on-error` when iterating on an existing part.
- **Do not run `nx-proxy shutdown`** unless the user asks to stop the bridge.
