"""Iterate on the active demo flange part: add 4x corner mounting holes and outer corner fillets."""

import math
import NXOpen


def main():
    session = NXOpen.Session.GetSession()
    work_part = session.Parts.Work
    if work_part is None:
        raise RuntimeError("No active work part open.")

    bodies = list(work_part.Bodies)
    if not bodies:
        raise RuntimeError("No solid body in work part.")
    target_body = bodies[0]

    # 1. Add 4x corner mounting through-holes (D=8.5 mm clearance for M8 bolts)
    hole_coords = [
        (-38.0, -18.0),
        (38.0, -18.0),
        (38.0, 18.0),
        (-38.0, 18.0),
    ]
    created_holes = []
    for hx, hy in hole_coords:
        cyl = work_part.Features.CreateCylinderBuilder(NXOpen.Features.Feature.Null)
        try:
            cyl.Type = NXOpen.Features.CylinderBuilder.Types.AxisDiameterAndHeight
            cyl.Origin = NXOpen.Point3d(hx, hy, -5.0)
            cyl.Direction = NXOpen.Vector3d(0.0, 0.0, 1.0)
            cyl.Diameter.RightHandSide = "8.5"
            cyl.Height.RightHandSide = "30"
            cyl.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract
            cyl.BooleanOption.SetTargetBodies([target_body])
            feat = cyl.Commit()
            created_holes.append(feat.JournalIdentifier)
        finally:
            cyl.Destroy()

    # 2. Find the 4 outer vertical corner edges of the 100x60x20 base block
    #    (x = +-50, y = +-30, z spanning 0..20) and blend them with R=6 mm.
    corner_edges = []
    for edge in target_body.GetEdges():
        if edge.SolidEdgeType != NXOpen.Edge.EdgeType.Linear:
            continue
        p1, p2 = edge.GetVertices()
        dx = abs(p1.X - p2.X)
        dy = abs(p1.Y - p2.Y)
        dz = abs(p1.Z - p2.Z)
        if dx < 1e-3 and dy < 1e-3 and abs(dz - 20.0) < 1e-3:
            if abs(abs(p1.X) - 50.0) < 1e-3 and abs(abs(p1.Y) - 30.0) < 1e-3:
                corner_edges.append(edge)

    blend_id = None
    if corner_edges:
        blend_builder = work_part.Features.CreateEdgeBlendBuilder(NXOpen.Features.Feature.Null)
        try:
            sc = work_part.ScCollectors.CreateCollector()
            rule = work_part.ScRuleFactory.CreateRuleEdgeDumb(corner_edges)
            sc.ReplaceRules([rule], False)
            blend_builder.AddChainset(sc, "6.0")
            blend_feat = blend_builder.Commit()
            blend_id = blend_feat.JournalIdentifier
        finally:
            blend_builder.Destroy()

    # Refit Isometric view
    try:
        work_part.ModelingViews.WorkView.Orient(
            NXOpen.View.Canned.Isometric,
            NXOpen.View.ScaleAdjustment.Fit,
        )
    except Exception:
        pass

    print("Added {} mounting holes and corner blend {} ({} edges).".format(
        len(created_holes), blend_id, len(corner_edges)
    ))
    return {
        "holes": created_holes,
        "corner_edges_blended": len(corner_edges),
        "blend_feature": blend_id,
        "total_features": len(list(work_part.Features)),
    }


if __name__ == "__main__":
    main()
