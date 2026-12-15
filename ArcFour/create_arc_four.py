"""Arc Four wall hat rack. Run through nx_proxy in an interactive NX session.

X runs along the rail, Y points up, and Z projects out from the wall.
The rail, inlay, rosettes, hooks, collars and hat rests are separate solids.
"""
import math
from pathlib import Path

import NXOpen as N
import NXOpen.Features
import NXOpen.Gateway
import NXOpen.GeometricUtilities


P, V = N.Point3d, N.Vector3d
X, Y, Z = (1., 0., 0.), (0., 1., 0.), (0., 0., 1.)
UPDATE = N.SmartObject.UpdateOption.WithinModeling
BOOL = N.GeometricUtilities.BooleanOperation.BooleanType
STATIONS = (-345., -115., 115., 345.)
TEAL, BRASS, GRAPHITE, OAK = 177, 45, 173, 154


class Profile:
    """Create a native sketch in a local orthonormal frame."""

    def __init__(self, part, name, origin, u=X, v=Y):
        self.part, self.name, self.origin = part, name, origin
        self.u, self.v = u, v
        frame = part.Xforms.CreateXform(P(*origin), V(*u), V(*v), UPDATE, 1.)
        csys = part.CoordinateSystems.CreateCoordinateSystem(frame, UPDATE)
        b = part.Sketches.CreateSimpleSketchInPlaceBuilder()
        try:
            b.UseWorkPartOrigin = False
            b.CoordinateSystem = csys
            self.sketch = b.Commit()
        finally:
            b.Destroy()
        self.sketch.SetName(name + " profile")

    def __enter__(self):
        self.sketch.Activate(N.Sketch.ViewReorient.FalseValue)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.sketch.Update()
        finally:
            self.sketch.Deactivate(N.Sketch.ViewReorient.FalseValue, N.Sketch.UpdateLevel.Model)

    def point(self, a, b):
        return P(*(o + a*u + b*v for o, u, v in zip(self.origin, self.u, self.v)))

    def line(self, a, b):
        curve = self.part.Curves.CreateLine(self.point(*a), self.point(*b))
        self.sketch.AddGeometry(curve, N.Sketch.InferConstraintsOption.InferNoConstraints)

    def arc(self, center, radius, start=0., end=360.):
        curve = self.part.Curves.CreateArc(
            self.point(*center), V(*self.u), V(*self.v), float(radius),
            math.radians(start), math.radians(end))
        self.sketch.AddGeometry(curve, N.Sketch.InferConstraintsOption.InferNoConstraints)

    def capsule(self, r):
        self.line((-380, -r), (380, -r))
        self.arc((380, 0), r, -90, 90)
        self.line((380, r), (-380, r))
        self.arc((-380, 0), r, 90, 270)

    def extrude(self, direction, end, target=None, start=0):
        p = self.part
        b = p.Features.CreateExtrudeBuilder(N.Features.Feature.Null)
        try:
            section = p.Sections.CreateSection(.00095, .001, .05)
            b.Section = section
            curves = [c for c in self.sketch.GetAllGeometry() if isinstance(c, N.Curve)]
            rule = p.ScRuleFactory.CreateRuleCurveDumb(curves)
            null = N.NXObject.Null
            section.AddToSection([rule], null, null, null, P(*self.origin),
                                 N.Section.Mode.Create, False)
            b.Direction = p.Directions.CreateDirection(P(*self.origin), V(*direction), UPDATE)
            b.Limits.StartExtend.Value.RightHandSide = str(start)
            b.Limits.EndExtend.Value.RightHandSide = str(end)
            b.BooleanOperation.Type = BOOL.Subtract if target is not None else BOOL.Create
            if target is not None:
                b.BooleanOperation.SetTargetBodies([target])
            f = b.Commit()
            f.SetName(self.name)
            return list(f.GetBodies())
        finally:
            b.Destroy()


def soften(part, bodies, radius, name, keep=lambda a, b: True):
    edges = [e for body in bodies for e in body.GetEdges() if keep(*e.GetVertices())]
    if not edges:
        raise ValueError("No edges for " + name)
    b = part.Features.CreateEdgeBlendBuilder(N.Features.Feature.Null)
    try:
        sc = part.ScCollectors.CreateCollector()
        sc.ReplaceRules([part.ScRuleFactory.CreateRuleEdgeDumb(edges)], False)
        b.AddChainset(sc, str(radius))
        b.Commit().SetName(name)
    finally:
        b.Destroy()


def finish(session, bodies, label, color):
    for i, body in enumerate(bodies, 1):
        body.SetName(label if len(bodies) == 1 else "{} {}".format(label, i))
    change = session.DisplayManager.NewDisplayModification()
    try:
        change.ApplyToAllFaces = True
        change.NewColor = color
        change.Apply(bodies)
    finally:
        change.Dispose()


def wall_holes(part, rail):
    pts = [part.Points.CreatePoint(P(x, 0., 26.)) for x in (-409., 409.)]
    hole = N.Features.HolePackageBuilder
    b = part.Features.CreateHolePackageBuilder(N.Features.HolePackage.Null)
    try:
        b.Tolerance = .001
        b.Type = hole.Types.GeneralHole
        b.GeneralHoleForm = hole.HoleForms.Counterbored
        b.GeneralCounterboreDiameter.RightHandSide = "14"
        b.GeneralCounterboreDepth.RightHandSide = "6"
        b.GeneralCounterboreHoleDiameter.RightHandSide = "6.5"
        b.HoleDepthLimitOption = hole.HoleDepthLimitOptions.ThroughBody
        b.CustomStartChamferEnabled = True
        b.CustomStartChamferOffset.RightHandSide = "0.6"
        b.CustomStartChamferAngle.RightHandSide = "45"
        b.BooleanOperation.Type = BOOL.Subtract
        b.BooleanOperation.SetTargetBodies([rail])
        b.ProjectionDirection.ProjectDirectionMethod = N.GeometricUtilities.ProjectionOptions.DirectionType.Vector
        b.ProjectionDirection.ProjectVector = part.Directions.CreateDirection(
            P(0., 0., 26.), V(0., 0., -1.), UPDATE)
        b.HolePosition.SetAllowedEntityTypes(N.Section.AllowTypes.OnlyPoints)
        for pt in pts:
            b.HolePosition.AddSmartPoint(pt, .001)
        b.Commit().SetName("Wall fixings - 818 mm centres")
    finally:
        b.Destroy()
    for pt in pts:
        pt.Blank()


def build(session, part):
    mm = part.UnitCollection.FindObject("MilliMeter")
    for equation in ("rail_edge=6", "arm_width=24", "arm_fillet=6.5",
                     "rest_height=30", "rest_round=13", "inlay_depth=1.5"):
        part.Expressions.CreateNumberExpression(equation, mm)

    with Profile(part, "Back rail", (0., 0., 0.)) as sk:
        sk.capsule(70)
    rail, = sk.extrude(Z, 26)
    soften(part, [rail], "rail_edge", "Rail roundover", lambda a, b: abs(a.Z-b.Z) < .001)
    wall_holes(part, rail)
    for name, target in (("Inlay recess", rail), ("Brass stringing", None)):
        with Profile(part, name, (0., 0., 26.)) as sk:
            sk.capsule(59)
            sk.capsule(56.5)
        bodies = sk.extrude((0., 0., -1.), "inlay_depth", target)
    finish(session, [rail], "Enamel rail", TEAL)
    finish(session, bodies, "Brass inlay", BRASS)

    def discs(label, origin, plane_y, axis, radius, height, blend, color):
        with Profile(part, label, origin, X, plane_y) as profile:
            for x in STATIONS:
                profile.arc((x, 0), radius)
        group = profile.extrude(axis, height)
        soften(part, group, blend, label + " roundover")
        finish(session, group, label, color)
        return group

    rings = discs("Rosette", (0., -21., 26.), Y, Z, 32, 4, 1.4, BRASS)
    hubs = discs("Hub", (0., -21., 30.), Y, Z, 27, 5, 2, GRAPHITE)
    arms = []
    for i, x in enumerate(STATIONS, 1):
        # Two concentric quadrants tangent to a horizontal foot and vertical neck.
        with Profile(part, "Hook {}".format(i), (x, 0., 0.), Z, Y) as sk:
            sk.line((35, -30), (94, -30))
            sk.arc((94, 23), 53, -90, 0)
            sk.line((147, 23), (147, 49))
            sk.line((147, 49), (129, 49))
            sk.line((129, 49), (129, 23))
            sk.arc((94, 23), 35, -90, 0)
            sk.line((94, -12), (35, -12))
            sk.line((35, -12), (35, -30))
        arm, = sk.extrude(X, "arm_width/2", start="-arm_width/2")
        arms.append(arm)
    soften(part, arms, "arm_fillet", "Rounded hook rails",
           lambda a, b: abs(a.X-b.X) < .001 and abs(a.Z-b.Z) > .001)
    finish(session, arms, "Hook", GRAPHITE)
    collars = discs("Collar", (0., 49., 138.), Z, Y, 17, 7, 2, BRASS)
    rests = discs("Oak hat rest", (0., 56., 138.), Z, Y, 36, "rest_height", "rest_round", OAK)
    session.DisplayManager.BlankObjects(list(part.Sketches))

    groups = [rings, hubs, arms, collars, rests]
    if any(len(g) != len(STATIONS) for g in groups):
        raise ValueError("Incomplete hook set")
    measure = session.Measurement
    for left, right in zip([[rail]] + groups, groups):
        for body in right:
            if min(measure.GetMinimumDistance(a, body)[0] for a in left) > .001:
                raise ValueError("Detached component " + body.Name)


def frame(part):
    view = part.ModelingViews.WorkView
    N.Session.GetSession().DisplayManager.BlankObjects(list(part.Points))
    view.WcsVisibility = False
    view.TriadVisibility = False
    view.RenderingStyle = N.View.RenderingStyleType.Shaded
    a, b = math.radians(43), math.radians(16)
    ca, sa, cb, sb = math.cos(a), math.sin(a), math.cos(b), math.sin(b)
    view.Orient(N.Matrix3x3(ca, 0., -sa, -sa*sb, cb, -ca*sb, sa*cb, sb, ca*cb))
    view.Fit()
    view.SetScale(view.Scale * .94)
    view.UpdateDisplay()


def snapshot(path):
    image = N.UI.GetUI().CreateImageExportBuilder()
    try:
        image.FileFormat = N.Gateway.ImageExportBuilder.FileFormats.Png
        image.FileName = str(path)
        image.BackgroundOption = N.Gateway.ImageExportBuilder.BackgroundOptions.CustomColor
        image.SetCustomBackgroundColor([.95, .945, .925])
        image.EnhanceEdges = True
        image.Commit()
    finally:
        image.Destroy()


def main():
    session = N.Session.GetSession()
    parts = session.Parts
    previous, work = parts.Display, parts.Work
    folder = Path(__file__).resolve().parent
    path = folder / "Arc_Four_Hat_Rack.prt"
    loaded = {p.Leaf.lower() for p in parts}
    i = 1
    while path.exists() or path.stem.lower() in loaded or path.with_suffix(".png").exists():
        i += 1
        path = folder / ("Arc_Four_Hat_Rack_{}.prt".format(i))
    part = parts.NewDisplay(str(path), N.Part.Units.Millimeters)
    saved = False
    try:
        parts.SetWork(part)
        session.ApplicationSwitchImmediate("UG_APP_MODELING")
        build(session, part)
        bodies, features = list(part.Bodies), list(part.Features)
        if len(bodies) != 22 or not all(body.IsSolidBody for body in bodies):
            raise ValueError("Expected 22 solid bodies")
        errors = [f.JournalIdentifier for f in features if f.Suppressed or f.GetFeatureErrorMessages()]
        if errors:
            raise ValueError("Feature errors: " + str(errors))
        frame(part)
        snapshot(path.with_suffix(".png"))
        status = part.Save(N.BasePart.SaveComponents.FalseValue, N.BasePart.CloseAfterSave.FalseValue)
        try:
            if status.NumberUnsavedParts or not path.is_file():
                raise IOError("NX did not save " + str(path))
            saved = True
        finally:
            status.Dispose()
        return dict(path=str(path), solids=len(bodies), features=len(features),
                    sketches=len(list(part.Sketches)), expressions=len(list(part.Expressions)),
                    warnings=[f.JournalIdentifier for f in features if f.GetFeatureWarningMessages()])
    finally:
        if previous is not None:
            _, load_status = parts.SetDisplay(previous, False, False)
            load_status.Dispose()
            if work is not None and work.Tag != previous.Tag:
                parts.SetWork(work)
        if not saved:
            part.Close(N.BasePart.CloseWholeTree.FalseValue, N.BasePart.CloseModified.CloseModified, None)


if __name__ == "__main__":
    main()
