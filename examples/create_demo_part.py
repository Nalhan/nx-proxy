"""Create a simple machined flange/block with a central through-hole in the live NX session."""

import os
import time
import NXOpen


def main():
    session = NXOpen.Session.GetSession()

    part_path = os.path.join(
        os.environ.get("TEMP", os.getcwd()),
        "nx_proxy_demo_{}.prt".format(int(time.time())),
    )

    # Create a new millimeter part and display it
    work_part = session.Parts.NewDisplay(part_path, NXOpen.Part.Units.Millimeters)
    session.Parts.SetWork(work_part)

    # Switch to Modeling application so full modeling UI & Part Navigator are active
    try:
        session.ApplicationSwitchImmediate("UG_APP_MODELING")
    except Exception:
        pass

    # 1. Base rectangular block: 100 x 60 x 20 mm centered in X/Y on Z=0
    block_builder = work_part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
    try:
        block_builder.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        block_builder.SetOriginAndLengths(
            NXOpen.Point3d(-50.0, -30.0, 0.0),
            "100",
            "60",
            "20",
        )
        block_builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        block_feat = block_builder.Commit()
    finally:
        block_builder.Destroy()

    target_body = list(work_part.Bodies)[0]

    # 2. Central raised cylindrical boss: D=40 mm, H=15 mm on top of the block (Z=20..35)
    boss_builder = work_part.Features.CreateCylinderBuilder(NXOpen.Features.Feature.Null)
    try:
        boss_builder.Type = NXOpen.Features.CylinderBuilder.Types.AxisDiameterAndHeight
        boss_builder.Origin = NXOpen.Point3d(0.0, 0.0, 20.0)
        boss_builder.Direction = NXOpen.Vector3d(0.0, 0.0, 1.0)
        boss_builder.Diameter.RightHandSide = "40"
        boss_builder.Height.RightHandSide = "15"
        boss_builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Unite
        boss_builder.BooleanOption.SetTargetBodies([target_body])
        boss_feat = boss_builder.Commit()
    finally:
        boss_builder.Destroy()

    # 3. Central through-bore: D=20 mm subtracted all the way through (Z=-5..40)
    bore_builder = work_part.Features.CreateCylinderBuilder(NXOpen.Features.Feature.Null)
    try:
        bore_builder.Type = NXOpen.Features.CylinderBuilder.Types.AxisDiameterAndHeight
        bore_builder.Origin = NXOpen.Point3d(0.0, 0.0, -5.0)
        bore_builder.Direction = NXOpen.Vector3d(0.0, 0.0, 1.0)
        bore_builder.Diameter.RightHandSide = "20"
        bore_builder.Height.RightHandSide = "45"
        bore_builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract
        bore_builder.BooleanOption.SetTargetBodies([target_body])
        bore_feat = bore_builder.Commit()
    finally:
        bore_builder.Destroy()

    # Frame the part in an isometric view
    try:
        work_view = work_part.ModelingViews.WorkView
        work_view.Orient(
            NXOpen.View.Canned.Isometric,
            NXOpen.View.ScaleAdjustment.Fit,
        )
    except Exception:
        pass

    print("Created part:", work_part.FullPath)
    return {
        "part_leaf": work_part.Leaf,
        "part_path": work_part.FullPath,
        "features": [
            block_feat.JournalIdentifier,
            boss_feat.JournalIdentifier,
            bore_feat.JournalIdentifier,
        ],
        "body_count": len(list(work_part.Bodies)),
    }


if __name__ == "__main__":
    main()
