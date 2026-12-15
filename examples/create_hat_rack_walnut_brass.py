"""Build a standalone parametric Mid-Century Walnut & Brass Freestanding Hat Rack
using native Siemens NXOpen features in its own new millimeter part:

  - Turned walnut central column with sculpted crown & acorn finial (Sketch + Revolve)
  - 4 arched bentwood walnut stabilizer legs (tangent Arc-Line-Arc paths + Tube + Sphere tips)
  - 4 dark charcoal rubber leveling foot pads (Sketch + Extrude)
  - Suspended brushed-brass umbrella drip tray with inner dark mat (Sketch + Revolve)
  - 4 horizontal brass brace struts locking the drip tray to the arched legs (Tube)
  - 3 turned brushed-brass decorative hub collars (Sketch + Revolve)
  - Mid-height circular brushed-brass umbrella/scarf ring + 4 radial spokes (Tube)
  - Lower tier: 6 staggered S-curve brushed-brass coat/hat hooks + walnut ball knobs (Tube + Sphere)
  - Upper tier: 6 sweeping S-curve brushed-brass hat hooks + large walnut hat-cradle knobs (Tube + Sphere)
  - Native NX display colors (Deep Brown walnut, Medium Gold brushed brass, Dark Gray rubber pads)
"""

import math
import os
import time
import NXOpen


# NX Color Palette IDs (verified on live NX v2027 session)
COLOR_WALNUT = 162     # Deep Brown
COLOR_BRASS = 53       # Medium Gold
COLOR_CHARCOAL = 173   # Dark Gray


def _pt_rz(r, z, theta=0.0):
    """Convert cylindrical (r, z, theta) coordinates to NXOpen.Point3d."""
    return NXOpen.Point3d(r * math.cos(theta), r * math.sin(theta), z)


def _create_sketch_on_plane(work_part, origin, x_dir, y_dir, name):
    """Create a Sketch on an arbitrary plane defined by origin, x_dir, y_dir."""
    xform = work_part.Xforms.CreateXform(
        origin,
        x_dir,
        y_dir,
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


def _revolve_profile_xz(work_part, pts_rz, arc_segments=None, name="REVOLVE"):
    """Create a 360-degree revolved solid around the +Z axis from an XZ sketch profile.

    pts_rz: list of (r, z) tuples for straight polyline segments.
    arc_segments: optional dict mapping segment index i (from pts_rz[i] to pts_rz[i+1])
                  to (center_r, center_z, radius, start_rad, end_rad).
    """
    arc_segments = arc_segments or {}
    sk = _create_sketch_on_plane(
        work_part,
        NXOpen.Point3d(0.0, 0.0, 0.0),
        NXOpen.Vector3d(1.0, 0.0, 0.0),
        NXOpen.Vector3d(0.0, 0.0, 1.0),
        "SK_" + name,
    )
    sk.Activate(NXOpen.Sketch.ViewReorient.FalseValue)
    try:
        x_vec = NXOpen.Vector3d(1.0, 0.0, 0.0)
        z_vec = NXOpen.Vector3d(0.0, 0.0, 1.0)
        n = len(pts_rz)
        for i in range(n):
            if i in arc_segments:
                cr, cz, rad, a0, a1 = arc_segments[i]
                curve = work_part.Curves.CreateArc(
                    NXOpen.Point3d(cr, 0.0, cz),
                    x_vec,
                    z_vec,
                    rad,
                    a0,
                    a1,
                )
            else:
                r0, z0 = pts_rz[i]
                r1, z1 = pts_rz[(i + 1) % n]
                curve = work_part.Curves.CreateLine(
                    NXOpen.Point3d(r0, 0.0, z0),
                    NXOpen.Point3d(r1, 0.0, z1),
                )
            sk.AddGeometry(curve, NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
        sk.Update()
    finally:
        sk.Deactivate(NXOpen.Sketch.ViewReorient.FalseValue, NXOpen.Sketch.UpdateLevel.Model)

    before = set(b.Tag for b in work_part.Bodies)
    axis_pt = work_part.Points.CreatePoint(NXOpen.Point3d(0.0, 0.0, 0.0))
    axis_dir = work_part.Directions.CreateDirection(
        NXOpen.Point3d(0.0, 0.0, 0.0),
        NXOpen.Vector3d(0.0, 0.0, 1.0),
        NXOpen.SmartObject.UpdateOption.WithinModeling,
    )
    axis_obj = work_part.Axes.CreateAxis(
        axis_pt,
        axis_dir,
        NXOpen.SmartObject.UpdateOption.WithinModeling,
    )
    rb = work_part.Features.CreateRevolveBuilder(NXOpen.Features.Feature.Null)
    try:
        section = work_part.Sections.CreateSection(0.00095, 0.001, 0.05)
        rb.Section = section
        curves = [obj for obj in sk.GetAllGeometry() if isinstance(obj, NXOpen.Curve)]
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
        rb.Axis = axis_obj
        rb.Limits.StartExtend.Value.RightHandSide = "0"
        rb.Limits.EndExtend.Value.RightHandSide = "360"
        rb.BooleanOperation.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        rb.Commit()
    finally:
        rb.Destroy()

    new_bodies = [b for b in work_part.Bodies if b.Tag not in before]
    return new_bodies, [axis_pt, axis_obj]


def _make_tube(work_part, curves, outer_d, target_body=None):
    """Sweep a circular solid tube along a connected list of curves."""
    before = set(b.Tag for b in work_part.Bodies)
    tb = work_part.Features.CreateTubeBuilder(NXOpen.Features.Tube.Null)
    try:
        tb.Tolerance = 0.01
        tb.OuterDiameter.RightHandSide = "{:.4f}".format(outer_d)
        tb.InnerDiameter.RightHandSide = "0.0"
        tb.OutputOption = NXOpen.Features.TubeBuilder.Output.MultipleSegments
        if target_body is not None:
            tb.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Unite
            tb.BooleanOption.SetTargetBodies([target_body])
        else:
            tb.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create

        rule = work_part.ScRuleFactory.CreateRuleCurveDumb(curves)
        tb.PathSection.AddToSection(
            [rule],
            curves[0],
            NXOpen.NXObject.Null,
            NXOpen.NXObject.Null,
            NXOpen.Point3d(0.0, 0.0, 0.0),
            NXOpen.Section.Mode.Create,
            False,
        )
        tb.Commit()
    finally:
        tb.Destroy()

    new_bodies = [b for b in work_part.Bodies if b.Tag not in before]
    return new_bodies


def _make_sphere(work_part, center_pt, diameter, target_body=None):
    """Create a solid sphere at center_pt (Point3d)."""
    before = set(b.Tag for b in work_part.Bodies)
    pt = work_part.Points.CreatePoint(center_pt)
    sb = work_part.Features.CreateSphereBuilder(NXOpen.Features.Sphere.Null)
    try:
        sb.Type = NXOpen.Features.SphereBuilder.Types.CenterPointAndDiameter
        sb.CenterPoint = pt
        sb.Diameter.RightHandSide = "{:.4f}".format(diameter)
        if target_body is not None:
            sb.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Unite
            sb.BooleanOption.SetTargetBodies([target_body])
        else:
            sb.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        sb.Commit()
    finally:
        sb.Destroy()

    new_bodies = [b for b in work_part.Bodies if b.Tag not in before]
    return new_bodies, pt


def _extrude_cylinder(work_part, center_x, center_y, z_start, z_end, radius, name):
    """Create a vertical circular cylinder via Sketch + Extrude."""
    sk = _create_sketch_on_plane(
        work_part,
        NXOpen.Point3d(center_x, center_y, z_start),
        NXOpen.Vector3d(1.0, 0.0, 0.0),
        NXOpen.Vector3d(0.0, 1.0, 0.0),
        "SK_" + name,
    )
    sk.Activate(NXOpen.Sketch.ViewReorient.FalseValue)
    try:
        circle = work_part.Curves.CreateArc(
            NXOpen.Point3d(center_x, center_y, z_start),
            NXOpen.Vector3d(1.0, 0.0, 0.0),
            NXOpen.Vector3d(0.0, 1.0, 0.0),
            radius,
            0.0,
            2.0 * math.pi,
        )
        sk.AddGeometry(circle, NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
        sk.Update()
    finally:
        sk.Deactivate(NXOpen.Sketch.ViewReorient.FalseValue, NXOpen.Sketch.UpdateLevel.Model)

    before = set(b.Tag for b in work_part.Bodies)
    ext = work_part.Features.CreateExtrudeBuilder(NXOpen.Features.Feature.Null)
    try:
        section = work_part.Sections.CreateSection(0.00095, 0.001, 0.05)
        ext.Section = section
        curves = [obj for obj in sk.GetAllGeometry() if isinstance(obj, NXOpen.Curve)]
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
            NXOpen.Vector3d(0.0, 0.0, 1.0),
            NXOpen.SmartObject.UpdateOption.WithinModeling,
        )
        ext.Limits.StartExtend.Value.RightHandSide = "0"
        ext.Limits.EndExtend.Value.RightHandSide = "{:.4f}".format(z_end - z_start)
        ext.BooleanOperation.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        ext.Commit()
    finally:
        ext.Destroy()

    new_bodies = [b for b in work_part.Bodies if b.Tag not in before]
    return new_bodies


def _apply_color(session, bodies, color_id):
    """Apply an NX palette color to a list of displayable bodies."""
    if not bodies:
        return
    dm = session.DisplayManager.NewDisplayModification()
    try:
        dm.ApplyToAllFaces = True
        dm.NewColor = color_id
        dm.Apply(bodies)
    finally:
        dm.Dispose()


def _create_s_hook_curves(work_part, theta, r_start, z_start, r1, r2, join_deg, end_deg):
    """Create a C1-tangent 2-arc S-curve hook path in the radial-Z plane at angle theta.

    Arc 1 (convex-up shoulder): center at (r_start, z_start - r1), from join_deg to 90 deg.
    Arc 2 (concave-up hat cradle): tangent to Arc 1 at join_deg, sweeping from (join_deg - 180)
                                   up to end_deg.
    Returns (curves_list, tip_point3d).
    """
    rad_dir = NXOpen.Vector3d(math.cos(theta), math.sin(theta), 0.0)
    z_dir = NXOpen.Vector3d(0.0, 0.0, 1.0)

    join_rad = math.radians(join_deg)
    end_rad = math.radians(end_deg)

    c1_r = r_start
    c1_z = z_start - r1
    arc1 = work_part.Curves.CreateArc(
        _pt_rz(c1_r, c1_z, theta),
        rad_dir,
        z_dir,
        r1,
        join_rad,
        math.pi / 2.0,
    )

    p1_r = c1_r + r1 * math.cos(join_rad)
    p1_z = c1_z + r1 * math.sin(join_rad)

    c2_r = p1_r + r2 * math.cos(join_rad)
    c2_z = p1_z + r2 * math.sin(join_rad)
    arc2_start = join_rad - math.pi
    arc2 = work_part.Curves.CreateArc(
        _pt_rz(c2_r, c2_z, theta),
        rad_dir,
        z_dir,
        r2,
        arc2_start,
        end_rad,
    )

    tip_r = c2_r + r2 * math.cos(end_rad)
    tip_z = c2_z + r2 * math.sin(end_rad)
    tip_pt = _pt_rz(tip_r, tip_z, theta)
    return [arc1, arc2], tip_pt


def main():
    session = NXOpen.Session.GetSession()
    out_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "walnut_brass_hat_rack",
    )
    os.makedirs(out_dir, exist_ok=True)
    part_path = os.path.join(
        out_dir,
        "walnut_brass_hat_rack_{}.prt".format(int(time.time())),
    )

    work_part = session.Parts.NewDisplay(part_path, NXOpen.Part.Units.Millimeters)
    session.Parts.SetWork(work_part)
    try:
        session.ApplicationSwitchImmediate("UG_APP_MODELING")
    except Exception:
        pass

    walnut_bodies = []
    brass_bodies = []
    charcoal_bodies = []
    construction_curves = []
    construction_helpers = []

    # ------------------------------------------------------------------
    # 1. Turned Walnut Central Column + Sculpted Acorn Finial (Revolve)
    # ------------------------------------------------------------------
    finial_center_z = 1650.0
    finial_r = math.hypot(14.0, 24.0)  # 27.784888 mm
    finial_a0 = math.atan2(-24.0, 14.0)
    finial_a1 = math.radians(75.0)
    finial_top_r = finial_r * math.cos(finial_a1)
    finial_top_z = finial_center_z + finial_r * math.sin(finial_a1)

    column_pts = [
        (0.0, 46.0),
        (34.0, 46.0),
        (34.0, 76.0),
        (28.0, 84.0),
        (28.0, 224.0),
        (34.0, 232.0),
        (34.0, 264.0),
        (26.0, 278.0),
        (24.0, 540.0),
        (24.0, 580.0),
        (21.5, 1232.0),
        (21.5, 1288.0),
        (19.5, 1516.0),
        (19.5, 1578.0),
        (25.0, 1590.0),
        (25.0, 1604.0),
        (14.0, 1618.0),
        (14.0, 1626.0),               # index 17 -> arc to index 18
        (finial_top_r, finial_top_z), # index 18
        (8.5, 1680.5),
        (0.0, 1694.0),
    ]
    column_arcs = {
        17: (0.0, finial_center_z, finial_r, finial_a0, finial_a1),
    }
    col_bodies, col_helpers = _revolve_profile_xz(work_part, column_pts, column_arcs, "COLUMN")
    walnut_bodies.extend(col_bodies)
    construction_helpers.extend(col_helpers)
    main_column = col_bodies[0]

    # ------------------------------------------------------------------
    # 2. Suspended Brushed-Brass Umbrella Drip Tray + Dark Inner Mat
    # ------------------------------------------------------------------
    tray_pts = [
        (26.0, 48.0),
        (118.0, 48.0),
        (132.0, 62.0),
        (132.0, 84.0),
        (125.0, 84.0),
        (123.0, 64.0),
        (112.0, 56.0),
        (26.0, 56.0),
    ]
    tray_bodies, tray_helpers = _revolve_profile_xz(work_part, tray_pts, name="DRIP_TRAY")
    brass_bodies.extend(tray_bodies)
    construction_helpers.extend(tray_helpers)

    mat_pts = [
        (34.0, 56.0),
        (111.0, 56.0),
        (111.0, 59.5),
        (34.0, 59.5),
    ]
    mat_bodies, mat_helpers = _revolve_profile_xz(work_part, mat_pts, name="DRIP_MAT")
    charcoal_bodies.extend(mat_bodies)
    construction_helpers.extend(mat_helpers)

    # ------------------------------------------------------------------
    # 3. 3 Turned Brushed-Brass Decorative Hub Collars
    # ------------------------------------------------------------------
    collars = [
        ("COLLAR_UMBRELLA", 22.0, 31.0, 544.0, 576.0, 3.0),
        ("COLLAR_LOWER_HOOKS", 20.0, 31.0, 1236.0, 1284.0, 4.0),
        ("COLLAR_UPPER_HOOKS", 18.0, 31.5, 1520.0, 1576.0, 4.5),
    ]
    for cname, r_in, r_out, z0, z1, bev in collars:
        c_pts = [
            (r_in, z0),
            (r_out - bev, z0),
            (r_out, z0 + bev),
            (r_out, z1 - bev),
            (r_out - bev, z1),
            (r_in, z1),
        ]
        cb, ch = _revolve_profile_xz(work_part, c_pts, name=cname)
        brass_bodies.extend(cb)
        construction_helpers.extend(ch)

    # ------------------------------------------------------------------
    # 4. 4 Arched Bentwood Walnut Legs + Two-Tone Brass/Rubber Feet + Struts
    # ------------------------------------------------------------------
    alpha = math.radians(32.0)
    slope = math.radians(-58.0)
    r1_leg = 70.0
    r2_leg = 55.0
    c1_r, c1_z = 18.0, 175.0
    p1_r = c1_r + r1_leg * math.cos(alpha)
    p1_z = c1_z + r1_leg * math.sin(alpha)
    L_leg = 196.02
    p2_r = p1_r + L_leg * math.cos(slope)
    p2_z = p1_z + L_leg * math.sin(slope)
    c2_r = p2_r + r2_leg * math.cos(alpha)
    c2_z = p2_z + r2_leg * math.sin(alpha)
    p3_r = c2_r
    p3_z = c2_z - r2_leg  # ~20.006 mm

    z_dir = NXOpen.Vector3d(0.0, 0.0, 1.0)
    for idx in range(4):
        theta = idx * (math.pi / 2.0)
        rad_dir = NXOpen.Vector3d(math.cos(theta), math.sin(theta), 0.0)

        a1 = work_part.Curves.CreateArc(
            _pt_rz(c1_r, c1_z, theta),
            rad_dir,
            z_dir,
            r1_leg,
            alpha,
            math.pi / 2.0,
        )
        ln = work_part.Curves.CreateLine(
            _pt_rz(p1_r, p1_z, theta),
            _pt_rz(p2_r, p2_z, theta),
        )
        a2 = work_part.Curves.CreateArc(
            _pt_rz(c2_r, c2_z, theta),
            rad_dir,
            z_dir,
            r2_leg,
            alpha - math.pi,
            -math.pi / 2.0,
        )
        leg_curves = [a1, ln, a2]
        construction_curves.extend(leg_curves)

        # Unite arched bentwood leg directly with central walnut column
        _make_tube(work_part, leg_curves, 26.0, target_body=main_column)

        # Rounded walnut dome cap at the end of the leg tube
        _, tip_pt_obj = _make_sphere(
            work_part,
            _pt_rz(p3_r, p3_z, theta),
            26.0,
            target_body=main_column,
        )
        construction_helpers.append(tip_pt_obj)

        # Two-tone leveling foot: dark charcoal rubber pad (Z=0..7) + brass collar (Z=7..14)
        foot_x = p3_r * math.cos(theta)
        foot_y = p3_r * math.sin(theta)
        charcoal_bodies.extend(
            _extrude_cylinder(
                work_part, foot_x, foot_y, 0.0, 7.0, 19.0, "FOOT_RUBBER_{}".format(idx)
            )
        )
        brass_bodies.extend(
            _extrude_cylinder(
                work_part, foot_x, foot_y, 7.0, 14.0, 20.5, "FOOT_BRASS_{}".format(idx)
            )
        )

        # Horizontal brass structural brace strut connecting drip tray to leg at Z = 65 mm
        strut = work_part.Curves.CreateLine(
            _pt_rz(126.0, 65.0, theta),
            _pt_rz(170.0, 65.0, theta),
        )
        construction_curves.append(strut)
        brass_bodies.extend(_make_tube(work_part, [strut], 10.0))

    # ------------------------------------------------------------------
    # 5. Mid-Height Brushed-Brass Umbrella Ring + 4 Radial Spokes (Z = 560)
    # ------------------------------------------------------------------
    ring_curve = work_part.Curves.CreateArc(
        NXOpen.Point3d(0.0, 0.0, 560.0),
        NXOpen.Vector3d(1.0, 0.0, 0.0),
        NXOpen.Vector3d(0.0, 1.0, 0.0),
        135.0,
        0.0,
        2.0 * math.pi,
    )
    construction_curves.append(ring_curve)
    ring_bodies = _make_tube(work_part, [ring_curve], 12.0)
    brass_bodies.extend(ring_bodies)
    ring_body = ring_bodies[0]

    for idx in range(4):
        theta = math.radians(45.0 + 90.0 * idx)
        spoke = work_part.Curves.CreateLine(
            _pt_rz(25.0, 560.0, theta),
            _pt_rz(135.0, 560.0, theta),
        )
        construction_curves.append(spoke)
        _make_tube(work_part, [spoke], 10.0, target_body=ring_body)

    # ------------------------------------------------------------------
    # 6. Lower Hook Tier: 6 Staggered S-Curve Brass Hooks + Walnut Knobs
    # ------------------------------------------------------------------
    for idx in range(6):
        theta = math.radians(30.0 + 60.0 * idx)
        hook_curves, tip_pt = _create_s_hook_curves(
            work_part,
            theta=theta,
            r_start=22.0,
            z_start=1260.0,
            r1=42.0,
            r2=74.0,
            join_deg=52.0,
            end_deg=10.0,
        )
        construction_curves.extend(hook_curves)
        brass_bodies.extend(_make_tube(work_part, hook_curves, 11.0))

        knob_bodies, knob_pt = _make_sphere(work_part, tip_pt, 30.0)
        walnut_bodies.extend(knob_bodies)
        construction_helpers.append(knob_pt)

    # ------------------------------------------------------------------
    # 7. Upper Hat Hook Tier: 6 Sweeping S-Curve Brass Hooks + Large Walnut Knobs
    # ------------------------------------------------------------------
    for idx in range(6):
        theta = math.radians(60.0 * idx)
        hook_curves, tip_pt = _create_s_hook_curves(
            work_part,
            theta=theta,
            r_start=22.0,
            z_start=1548.0,
            r1=52.0,
            r2=104.0,
            join_deg=52.0,
            end_deg=14.0,
        )
        construction_curves.extend(hook_curves)
        brass_bodies.extend(_make_tube(work_part, hook_curves, 13.0))

        knob_bodies, knob_pt = _make_sphere(work_part, tip_pt, 38.0)
        walnut_bodies.extend(knob_bodies)
        construction_helpers.append(knob_pt)

    # ------------------------------------------------------------------
    # 8. Apply Material Colors & Clean Up Construction Geometry
    # ------------------------------------------------------------------
    _apply_color(session, walnut_bodies, COLOR_WALNUT)
    _apply_color(session, brass_bodies, COLOR_BRASS)
    _apply_color(session, charcoal_bodies, COLOR_CHARCOAL)

    to_blank = []
    to_blank.extend(list(work_part.Sketches))
    to_blank.extend(construction_curves)
    to_blank.extend(construction_helpers)
    if to_blank:
        session.DisplayManager.BlankObjects(to_blank)

    # Frame clean Isometric view
    try:
        work_part.ModelingViews.WorkView.Orient(
            NXOpen.View.Canned.Isometric,
            NXOpen.View.ScaleAdjustment.Fit,
        )
    except Exception:
        pass

    # Save part to disk
    work_part.Save(NXOpen.BasePart.SaveComponents.TrueValue, NXOpen.BasePart.CloseAfterSave.FalseValue)

    all_bodies = list(work_part.Bodies)
    all_features = list(work_part.Features)
    print("Created Mid-Century Walnut & Brass Hat Rack:", work_part.FullPath)
    return {
        "part_leaf": work_part.Leaf,
        "part_path": work_part.FullPath,
        "body_count": len(all_bodies),
        "feature_count": len(all_features),
        "walnut_bodies": len(walnut_bodies),
        "brass_bodies": len(brass_bodies),
        "charcoal_bodies": len(charcoal_bodies),
    }


if __name__ == "__main__":
    main()
