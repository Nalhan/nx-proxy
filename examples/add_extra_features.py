"""Add extra machined features to the active flange part:
  1. 4x M8 socket-head counterbores (D=14 mm, depth=5 mm from Z=20 down to Z=15)
  2. 6 mm x 3 mm shaft keyway slot cut into the +X wall of the D=20 mm central bore
  3. R=3 mm boss-to-base junction fillet (circular edge at Z=20, R=20)
  4. R=1.5 mm chamfer/blend on the top outer rim of the raised boss (Z=35, R=20)
"""

import math
import NXOpen


def _is_circle_at(edge, target_z, target_r, tol=0.25):
    if edge.SolidEdgeType != NXOpen.Edge.EdgeType.Circular:
        return False
    p1, p2 = edge.GetVertices()
    # Closed full circle has p1 == p2 on the circumference at Z = target_z
    if abs(p1.Z - target_z) > tol:
        return False
    r = math.hypot(p1.X, p1.Y)
    return abs(r - target_r) <= tol


def main():
    session = NXOpen.Session.GetSession()
    work_part = session.Parts.Work
    if work_part is None:
        raise RuntimeError("No active work part open.")

    target_body = list(work_part.Bodies)[0]
    added = []

    # 1. 4x Counterbores (D=14 mm, 5 mm deep from top face Z=20 -> Z=15)
    for hx, hy in [(-38.0, -18.0), (38.0, -18.0), (38.0, 18.0), (-38.0, 18.0)]:
        cb = work_part.Features.CreateCylinderBuilder(NXOpen.Features.Feature.Null)
        try:
            cb.Type = NXOpen.Features.CylinderBuilder.Types.AxisDiameterAndHeight
            cb.Origin = NXOpen.Point3d(hx, hy, 15.0)
            cb.Direction = NXOpen.Vector3d(0.0, 0.0, 1.0)
            cb.Diameter.RightHandSide = "14"
            cb.Height.RightHandSide = "8"
            cb.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract
            cb.BooleanOption.SetTargetBodies([target_body])
            feat = cb.Commit()
            added.append(("counterbore", feat.JournalIdentifier))
        finally:
            cb.Destroy()

    # 2. Keyway slot (6 mm wide in Y, 3 mm deep past R=10 bore wall on +X)
    #    Create tool block then explicitly Boolean-subtract from target_body
    kw = work_part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
    try:
        kw.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        kw.SetOriginAndLengths(
            NXOpen.Point3d(8.0, -3.0, -5.0),
            "5.0",   # X: 8..13 (3 mm past the R=10 bore radius)
            "6.0",   # Y: -3..+3 (standard 6 mm keyway width)
            "45.0",  # Z: full through-cut
        )
        kw.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        kw_feat = kw.Commit()
    finally:
        kw.Destroy()

    tool_bodies = [b for b in work_part.Bodies if b.Tag != target_body.Tag]
    if tool_bodies:
        bool_builder = work_part.Features.CreateBooleanBuilderUsingCollector(NXOpen.Features.BooleanFeature.Null)
        try:
            bool_builder.Operation = NXOpen.Features.Feature.BooleanType.Subtract
            target_sc = work_part.ScCollectors.CreateCollector()
            target_sc.ReplaceRules([work_part.ScRuleFactory.CreateRuleBodyDumb([target_body])], False)
            tool_sc = work_part.ScCollectors.CreateCollector()
            tool_sc.ReplaceRules([work_part.ScRuleFactory.CreateRuleBodyDumb(tool_bodies)], False)
            bool_builder.TargetBodyCollector = target_sc
            bool_builder.ToolBodyCollector = tool_sc
            sub_feat = bool_builder.Commit()
            added.append(("keyway_subtract", sub_feat.JournalIdentifier))
        finally:
            bool_builder.Destroy()

    # 3. R=3 mm boss-to-base junction fillet (Z=20, R=20)
    junction_edges = [e for e in target_body.GetEdges() if _is_circle_at(e, 20.0, 20.0)]
    if junction_edges:
        bb = work_part.Features.CreateEdgeBlendBuilder(NXOpen.Features.Feature.Null)
        try:
            sc = work_part.ScCollectors.CreateCollector()
            sc.ReplaceRules([work_part.ScRuleFactory.CreateRuleEdgeDumb(junction_edges)], False)
            bb.AddChainset(sc, "3.0")
            feat = bb.Commit()
            added.append(("boss_base_fillet", feat.JournalIdentifier))
        finally:
            bb.Destroy()

    # 4. R=1.5 mm top rim edge blend on the raised boss (Z=35, R=20)
    top_rim_edges = [e for e in target_body.GetEdges() if _is_circle_at(e, 35.0, 20.0)]
    if top_rim_edges:
        bb2 = work_part.Features.CreateEdgeBlendBuilder(NXOpen.Features.Feature.Null)
        try:
            sc2 = work_part.ScCollectors.CreateCollector()
            sc2.ReplaceRules([work_part.ScRuleFactory.CreateRuleEdgeDumb(top_rim_edges)], False)
            bb2.AddChainset(sc2, "1.5")
            feat = bb2.Commit()
            added.append(("boss_top_blend", feat.JournalIdentifier))
        finally:
            bb2.Destroy()

    # Refit Isometric view
    try:
        work_part.ModelingViews.WorkView.Orient(
            NXOpen.View.Canned.Isometric,
            NXOpen.View.ScaleAdjustment.Fit,
        )
    except Exception:
        pass

    print("Added {} extra features.".format(len(added)))
    return {
        "added": added,
        "total_features": len(list(work_part.Features)),
        "body_count": len(list(work_part.Bodies)),
    }


if __name__ == "__main__":
    main()
