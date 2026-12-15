"""Build a parametric flange using native NX features:
  - Sketch + Extrude (base plate 100 x 60 x 20 mm)
  - Edge Blend (R=6 mm on 4 outer vertical corners)
  - Sketch + Extrude Unite (D=40 x 15 mm central raised boss)
  - Native HolePackage (4x Counterbored M8 clearance holes: D8.5 thru, D14 x 5 c'bore, 0.5 mm lead-in chamfer)
  - Native HolePackage (D=20 mm central through-bore)
  - Sketch + Extrude Subtract (6 mm x 3 mm shaft keyway slot)
  - Edge Blend (R=3 mm boss-to-base junction fillet)
  - Native Chamfer (1.5 mm x 45 deg on top outer rim of boss)
"""

import math
import os
import time
import NXOpen


def _create_sketch_on_z(work_part, z_height, name):
    """Create a Sketch on the horizontal XY plane at z = z_height."""
    xform = work_part.Xforms.CreateXform(
        NXOpen.Point3d(0.0, 0.0, z_height),
        NXOpen.Vector3d(1.0, 0.0, 0.0),
        NXOpen.Vector3d(0.0, 1.0, 0.0),
        NXOpen.SmartObject.UpdateOption.WithinModeling,
        1.0,
    )
    csys = work_part.CoordinateSystems.CreateCoordinateSystem(
        xform,
        NXOpen.SmartObject.UpdateOption.WithinModeling,
    )

    sk_builder = work_part.Sketches.CreateSimpleSketchInPlaceBuilder()
    try:
        sk_builder.UseWorkPartOrigin = False
        sk_builder.CoordinateSystem = csys
        sketch = sk_builder.Commit()
    finally:
        sk_builder.Destroy()

    sketch.SetName(name)
    return sketch


def _extrude_sketch(work_part, sketch, direction_vec, start_dist, end_dist, bool_type, target_bodies=None):
    ext = work_part.Features.CreateExtrudeBuilder(NXOpen.Features.Feature.Null)
    try:
        section = work_part.Sections.CreateSection(0.00095, 0.001, 0.05)
        ext.Section = section
        ext.AllowSelfIntersectingSection(True)

        curves = [obj for obj in sketch.GetAllGeometry() if isinstance(obj, NXOpen.Curve)]
        rule = work_part.ScRuleFactory.CreateRuleCurveDumb(curves)
        section.AddToSection(
            [rule],
            NXOpen.NXObject.Null,
            NXOpen.NXObject.Null,
            NXOpen.NXObject.Null,
            NXOpen.Point3d(0.0, 0.0, 0.0),
            NXOpen.Section.Mode.Create,
            False,
        )

        ext.Direction = work_part.Directions.CreateDirection(
            NXOpen.Point3d(0.0, 0.0, 0.0),
            direction_vec,
            NXOpen.SmartObject.UpdateOption.WithinModeling,
        )
        ext.Limits.StartExtend.Value.RightHandSide = str(start_dist)
        ext.Limits.EndExtend.Value.RightHandSide = str(end_dist)
        ext.BooleanOperation.Type = bool_type
        if target_bodies:
            ext.BooleanOperation.SetTargetBodies(target_bodies)
        return ext.Commit()
    finally:
        ext.Destroy()


def _is_circle_at(edge, target_z, target_r, tol=0.25):
    if edge.SolidEdgeType != NXOpen.Edge.EdgeType.Circular:
        return False
    p1, _ = edge.GetVertices()
    if abs(p1.Z - target_z) > tol:
        return False
    return abs(math.hypot(p1.X, p1.Y) - target_r) <= tol


def main():
    session = NXOpen.Session.GetSession()
    part_path = os.path.join(
        os.environ.get("TEMP", os.getcwd()),
        "nx_native_flange_{}.prt".format(int(time.time())),
    )

    work_part = session.Parts.NewDisplay(part_path, NXOpen.Part.Units.Millimeters)
    session.Parts.SetWork(work_part)
    try:
        session.ApplicationSwitchImmediate("UG_APP_MODELING")
    except Exception:
        pass

    # ------------------------------------------------------------------
    # 1. Base Plate: Sketch (100 x 60 mm) + Extrude (0 -> 20 mm)
    # ------------------------------------------------------------------
    sk_base = _create_sketch_on_z(work_part, 0.0, "SKETCH_BASE_PLATE")
    sk_base.Activate(NXOpen.Sketch.ViewReorient.FalseValue)
    try:
        p1 = NXOpen.Point3d(-50.0, -30.0, 0.0)
        p2 = NXOpen.Point3d(50.0, -30.0, 0.0)
        p3 = NXOpen.Point3d(50.0, 30.0, 0.0)
        p4 = NXOpen.Point3d(-50.0, 30.0, 0.0)
        for a, b in ((p1, p2), (p2, p3), (p3, p4), (p4, p1)):
            ln = work_part.Curves.CreateLine(a, b)
            sk_base.AddGeometry(ln, NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
        sk_base.Update()
    finally:
        sk_base.Deactivate(NXOpen.Sketch.ViewReorient.FalseValue, NXOpen.Sketch.UpdateLevel.Model)

    _extrude_sketch(
        work_part,
        sk_base,
        NXOpen.Vector3d(0.0, 0.0, 1.0),
        "0",
        "20",
        NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create,
    )
    target_body = list(work_part.Bodies)[0]

    # ------------------------------------------------------------------
    # 2. Outer Vertical Corner Fillets: Native EdgeBlend (R=6 mm)
    # ------------------------------------------------------------------
    corner_edges = []
    for edge in target_body.GetEdges():
        if edge.SolidEdgeType != NXOpen.Edge.EdgeType.Linear:
            continue
        v1, v2 = edge.GetVertices()
        if abs(v1.X - v2.X) < 1e-3 and abs(v1.Y - v2.Y) < 1e-3 and abs(abs(v1.Z - v2.Z) - 20.0) < 1e-3:
            if abs(abs(v1.X) - 50.0) < 1e-3 and abs(abs(v1.Y) - 30.0) < 1e-3:
                corner_edges.append(edge)

    if corner_edges:
        eb = work_part.Features.CreateEdgeBlendBuilder(NXOpen.Features.Feature.Null)
        try:
            sc = work_part.ScCollectors.CreateCollector()
            sc.ReplaceRules([work_part.ScRuleFactory.CreateRuleEdgeDumb(corner_edges)], False)
            eb.AddChainset(sc, "6.0")
            eb.Commit()
        finally:
            eb.Destroy()

    # ------------------------------------------------------------------
    # 3. Central Raised Boss: Sketch (D=40 mm on Z=20) + Extrude Unite (15 mm)
    # ------------------------------------------------------------------
    sk_boss = _create_sketch_on_z(work_part, 20.0, "SKETCH_BOSS")
    sk_boss.Activate(NXOpen.Sketch.ViewReorient.FalseValue)
    try:
        mat = work_part.NXMatrices.Create(
            NXOpen.Matrix3x3(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
        )
        circle = work_part.Curves.CreateArc(
            NXOpen.Point3d(0.0, 0.0, 20.0),
            mat,
            20.0,
            0.0,
            2.0 * math.pi,
        )
        sk_boss.AddGeometry(circle, NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
        sk_boss.Update()
    finally:
        sk_boss.Deactivate(NXOpen.Sketch.ViewReorient.FalseValue, NXOpen.Sketch.UpdateLevel.Model)

    _extrude_sketch(
        work_part,
        sk_boss,
        NXOpen.Vector3d(0.0, 0.0, 1.0),
        "0",
        "15",
        NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Unite,
        [target_body],
    )

    # ------------------------------------------------------------------
    # 4. 4x M8 Counterbored Mounting Holes: Single Native HolePackage!
    # ------------------------------------------------------------------
    cbore_pts = [
        work_part.Points.CreatePoint(NXOpen.Point3d(x, y, 20.0))
        for x, y in [(-38.0, -18.0), (38.0, -18.0), (38.0, 18.0), (-38.0, 18.0)]
    ]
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
        for pt in cbore_pts:
            hb.HolePosition.AddSmartPoint(pt, 0.001)

        hb.Commit()
    finally:
        hb.Destroy()

    # ------------------------------------------------------------------
    # 5. Central D=20 mm Through-Bore: Native HolePackage (Simple Hole)
    # ------------------------------------------------------------------
    bore_pt = work_part.Points.CreatePoint(NXOpen.Point3d(0.0, 0.0, 35.0))
    hb2 = work_part.Features.CreateHolePackageBuilder(NXOpen.Features.HolePackage.Null)
    try:
        hb2.Tolerance = 0.001
        hb2.Type = NXOpen.Features.HolePackageBuilder.Types.GeneralHole
        hb2.GeneralHoleForm = NXOpen.Features.HolePackageBuilder.HoleForms.Simple
        hb2.GeneralSimpleHoleDiameter.RightHandSide = "20.0"
        hb2.HoleDepthLimitOption = NXOpen.Features.HolePackageBuilder.HoleDepthLimitOptions.ThroughBody
        hb2.CustomStartChamferEnabled = True
        hb2.CustomStartChamferOffset.RightHandSide = "0.5"
        hb2.CustomStartChamferAngle.RightHandSide = "45"
        hb2.BooleanOperation.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract
        hb2.BooleanOperation.SetTargetBodies([target_body])

        hb2.ProjectionDirection.ProjectDirectionMethod = (
            NXOpen.GeometricUtilities.ProjectionOptions.DirectionType.Vector
        )
        hb2.ProjectionDirection.ProjectVector = work_part.Directions.CreateDirection(
            NXOpen.Point3d(0.0, 0.0, 35.0),
            NXOpen.Vector3d(0.0, 0.0, -1.0),
            NXOpen.SmartObject.UpdateOption.WithinModeling,
        )

        hb2.HolePosition.SetAllowedEntityTypes(NXOpen.Section.AllowTypes.OnlyPoints)
        hb2.HolePosition.AddSmartPoint(bore_pt, 0.001)
        hb2.Commit()
    finally:
        hb2.Destroy()

    # ------------------------------------------------------------------
    # 6. Shaft Keyway Slot: Sketch (6 x 5 mm on Z=35) + Extrude Subtract
    # ------------------------------------------------------------------
    sk_kw = _create_sketch_on_z(work_part, 35.0, "SKETCH_KEYWAY")
    sk_kw.Activate(NXOpen.Sketch.ViewReorient.FalseValue)
    try:
        k1 = NXOpen.Point3d(8.0, -3.0, 35.0)
        k2 = NXOpen.Point3d(13.0, -3.0, 35.0)
        k3 = NXOpen.Point3d(13.0, 3.0, 35.0)
        k4 = NXOpen.Point3d(8.0, 3.0, 35.0)
        for a, b in ((k1, k2), (k2, k3), (k3, k4), (k4, k1)):
            ln = work_part.Curves.CreateLine(a, b)
            sk_kw.AddGeometry(ln, NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
        sk_kw.Update()
    finally:
        sk_kw.Deactivate(NXOpen.Sketch.ViewReorient.FalseValue, NXOpen.Sketch.UpdateLevel.Model)

    _extrude_sketch(
        work_part,
        sk_kw,
        NXOpen.Vector3d(0.0, 0.0, -1.0),
        "-2",
        "40",
        NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract,
        [target_body],
    )

    # ------------------------------------------------------------------
    # 7. Boss-to-Base Junction Fillet: Native EdgeBlend (R=3 mm)
    # ------------------------------------------------------------------
    junction_edges = [e for e in target_body.GetEdges() if _is_circle_at(e, 20.0, 20.0)]
    if junction_edges:
        eb2 = work_part.Features.CreateEdgeBlendBuilder(NXOpen.Features.Feature.Null)
        try:
            sc = work_part.ScCollectors.CreateCollector()
            sc.ReplaceRules([work_part.ScRuleFactory.CreateRuleEdgeDumb(junction_edges)], False)
            eb2.AddChainset(sc, "3.0")
            eb2.Commit()
        finally:
            eb2.Destroy()

    # ------------------------------------------------------------------
    # 8. Boss Top Rim Chamfer: Native Chamfer (1.5 mm x 45 deg)
    # ------------------------------------------------------------------
    top_rim_edges = [e for e in target_body.GetEdges() if _is_circle_at(e, 35.0, 20.0)]
    if top_rim_edges:
        ch = work_part.Features.CreateChamferBuilder(NXOpen.Features.Chamfer.Null)
        try:
            ch.Option = NXOpen.Features.ChamferBuilder.ChamferOption.SymmetricOffsets
            ch.Method = NXOpen.Features.ChamferBuilder.OffsetMethod.EdgesAlongFaces
            ch.FirstOffset = "1.5"
            sc = work_part.ScCollectors.CreateCollector()
            sc.ReplaceRules([work_part.ScRuleFactory.CreateRuleEdgeDumb(top_rim_edges)], False)
            ch.SmartCollector = sc
            ch.Commit()
        finally:
            ch.Destroy()

    # Frame Isometric
    try:
        work_part.ModelingViews.WorkView.Orient(
            NXOpen.View.Canned.Isometric,
            NXOpen.View.ScaleAdjustment.Fit,
        )
    except Exception:
        pass

    feats = [(f.FeatureType, f.JournalIdentifier) for f in work_part.Features]
    print("Created native parametric flange:", work_part.FullPath)
    return {
        "part_leaf": work_part.Leaf,
        "body_count": len(list(work_part.Bodies)),
        "features": feats,
    }


if __name__ == "__main__":
    main()
