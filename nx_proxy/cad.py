"""High-level native-feature CAD helpers for Siemens NXOpen.

Designed so both humans and smaller/local AI models (e.g. Qwen) can build
clean, parametric Siemens NX models in a few readable lines without writing
hundreds of lines of raw NXOpen builder boilerplate.

Every helper:
  - Creates genuine native NX features (Sketch, Extrude, Revolve, HolePackage,
    EdgeBlend, Chamfer, Shell, Boolean) rather than crude primitives.
  - Accepts plain Python numbers/tuples (no manual Point3d/Vector3d wrapping).
  - Always destroys NX builders inside `finally:`.
  - Returns real NXOpen objects so you can mix `cad.*` with raw `NXOpen` freely.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import NXOpen  # type: ignore
except ImportError:  # Allows importing `nx_proxy.cad` for docs/CLI outside NX
    NXOpen = None  # type: ignore

try:
    import NXOpen.UF  # type: ignore
except ImportError:
    pass


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _require_nx() -> Any:
    if NXOpen is None:
        raise RuntimeError("nx_proxy.cad must run inside a Siemens NX session (via `nx-proxy run` or `exec`).")
    return NXOpen


def _session() -> Any:
    return _require_nx().Session.GetSession()


def _uf() -> Any:
    _require_nx()
    return NXOpen.UF.UFSession.GetUFSession()


def _pt3(pt: Sequence[float], default_z: float = 0.0) -> Any:
    nx = _require_nx()
    if len(pt) == 2:
        return nx.Point3d(float(pt[0]), float(pt[1]), float(default_z))
    if len(pt) == 3:
        return nx.Point3d(float(pt[0]), float(pt[1]), float(pt[2]))
    raise ValueError("Expected a 2D (x, y) or 3D (x, y, z) point, got: {!r}".format(pt))


def _vec3(v: Sequence[float]) -> Any:
    nx = _require_nx()
    if len(v) != 3:
        raise ValueError("Expected a 3D vector (dx, dy, dz), got: {!r}".format(v))
    return nx.Vector3d(float(v[0]), float(v[1]), float(v[2]))


def _unit_vec(v: Sequence[float]) -> Tuple[float, float, float]:
    x, y, z = float(v[0]), float(v[1]), float(v[2])
    mag = math.sqrt(x * x + y * y + z * z)
    if mag < 1e-12:
        raise ValueError("Direction vector cannot be zero: {!r}".format(v))
    return (x / mag, y / mag, z / mag)


def _cross(a: Tuple[float, float, float], b: Tuple[float, float, float]) -> Tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _plane_frame(
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    z: Optional[float] = None,
) -> Tuple[Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float]]:
    """Return (origin, x_axis, y_axis, normal) for a named sketch plane."""
    key = str(plane).strip().upper()
    if key == "XY":
        x_ax, y_ax, norm = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
    elif key == "XZ":
        x_ax, y_ax, norm = (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)
    elif key == "YZ":
        x_ax, y_ax, norm = (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)
    else:
        raise ValueError("`plane` must be 'XY', 'XZ', or 'YZ', got: {!r}".format(plane))

    if origin is not None:
        ox, oy, oz = float(origin[0]), float(origin[1]), float(origin[2])
    else:
        ox, oy, oz = 0.0, 0.0, float(z) if z is not None else 0.0

    return (ox, oy, oz), x_ax, y_ax, norm


def _local_to_world(
    frame: Tuple[Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float]],
    u: float,
    v: float,
) -> Tuple[float, float, float]:
    orig, x_ax, y_ax, _ = frame
    return (
        orig[0] + u * x_ax[0] + v * y_ax[0],
        orig[1] + u * x_ax[1] + v * y_ax[1],
        orig[2] + u * x_ax[2] + v * y_ax[2],
    )


def _bool_enum(boolean: str) -> Any:
    nx = _require_nx()
    bt = nx.GeometricUtilities.BooleanOperation.BooleanType
    mapping = {
        "create": bt.Create,
        "unite": bt.Unite,
        "subtract": bt.Subtract,
        "intersect": bt.Intersect,
    }
    key = str(boolean).strip().lower()
    if key not in mapping:
        raise ValueError("`boolean` must be one of {}, got: {!r}".format(sorted(mapping.keys()), boolean))
    return mapping[key]


def _resolve_target(target: Any, part: Any = None) -> Any:
    if target is not None:
        return target
    bs = bodies(part=part, solid_only=True)
    if not bs:
        raise ValueError("No target solid body found in the active work part. Create a base body first.")
    return bs[0]


def _matrix_from_axes(
    x_ax: Tuple[float, float, float],
    y_ax: Tuple[float, float, float],
    z_ax: Tuple[float, float, float],
) -> Any:
    nx = _require_nx()
    return nx.Matrix3x3(
        x_ax[0], x_ax[1], x_ax[2],
        y_ax[0], y_ax[1], y_ax[2],
        z_ax[0], z_ax[1], z_ax[2],
    )


# ---------------------------------------------------------------------------
# Part, Bodies, Expressions, View & Export
# ---------------------------------------------------------------------------


def new_part(
    name: str = "part",
    units: str = "mm",
    directory: Optional[str] = None,
    modeling: bool = True,
) -> Any:
    """Create and display a new NX part (units: 'mm' or 'inch') and switch to Modeling."""
    nx = _require_nx()
    session = _session()
    u = str(units).strip().lower()
    unit_enum = nx.Part.Units.Inches if u in ("in", "inch", "inches") else nx.Part.Units.Millimeters

    folder = directory or os.environ.get("TEMP", os.getcwd())
    safe_name = name[:-4] if name.lower().endswith(".prt") else name
    part_path = os.path.join(folder, "{}_{}.prt".format(safe_name, int(time.time())))

    part = session.Parts.NewDisplay(part_path, unit_enum)
    session.Parts.SetWork(part)
    if modeling:
        try:
            session.ApplicationSwitchImmediate("UG_APP_MODELING")
        except Exception:
            pass
    return part


def work_part() -> Any:
    """Return the active NX work part (raises a clear error if none is open)."""
    part = _session().Parts.Work
    if part is None:
        raise RuntimeError("No active work part in NX. Call cad.new_part('my_part') first.")
    return part


def bodies(part: Any = None, solid_only: bool = True) -> List[Any]:
    """Return solid (or all) bodies in the work part."""
    wp = part or work_part()
    out = []
    for b in wp.Bodies:
        if solid_only and not getattr(b, "IsSolidBody", True):
            continue
        out.append(b)
    return out


def body(index: int = 0, part: Any = None) -> Any:
    """Return the Nth solid body in the work part (default: first body)."""
    bs = bodies(part=part, solid_only=True)
    if not bs:
        raise ValueError("Work part has no solid bodies.")
    if index < -len(bs) or index >= len(bs):
        raise IndexError("Body index {} out of range (work part has {} solid bodies).".format(index, len(bs)))
    return bs[index]


def set_expression(name: str, value: Any, units: Optional[str] = None, part: Any = None) -> Any:
    """Create or update a named parametric NX expression (e.g. set_expression('wall_t', 4.0))."""
    wp = part or work_part()
    rhs = str(value)
    try:
        expr = wp.Expressions.FindObject(name)
        expr.RightHandSide = rhs
        _session().UpdateManager.DoUpdate(0)
        return expr
    except Exception:
        if units:
            return wp.Expressions.CreateWithUnits("{}={}".format(name, rhs), wp.UnitCollection.FindObject(units))
        return wp.Expressions.CreateExpression("Number", "{}={}".format(name, rhs))


def blank_sketches(part: Any = None) -> int:
    """Hide all sketches in the work part for a clean 3D view."""
    wp = part or work_part()
    sketches = list(wp.Sketches)
    if sketches:
        _session().DisplayManager.BlankObjects(sketches)
    return len(sketches)


def finish_view(view: str = "isometric", hide_sketches: bool = True, part: Any = None) -> None:
    """Hide construction sketches and orient+fit the viewport ('isometric', 'top', 'front', 'right', 'trimetric')."""
    nx = _require_nx()
    wp = part or work_part()
    if hide_sketches:
        try:
            blank_sketches(wp)
        except Exception:
            pass
    canned_map = {
        "isometric": nx.View.Canned.Isometric,
        "iso": nx.View.Canned.Isometric,
        "trimetric": nx.View.Canned.Trimetric,
        "top": nx.View.Canned.Top,
        "front": nx.View.Canned.Front,
        "right": nx.View.Canned.Right,
        "left": nx.View.Canned.Left,
        "back": nx.View.Canned.Back,
        "bottom": nx.View.Canned.Bottom,
    }
    canned = canned_map.get(str(view).strip().lower(), nx.View.Canned.Isometric)
    try:
        wp.ModelingViews.WorkView.Orient(canned, nx.View.ScaleAdjustment.Fit)
    except Exception:
        try:
            wp.ModelingViews.WorkView.Fit()
        except Exception:
            pass


def save_part(path: Optional[str] = None, part: Any = None) -> str:
    """Save the work part (or Save As `path`). Returns the saved path."""
    nx = _require_nx()
    wp = part or work_part()
    if path:
        wp.SaveAs(str(path))
        return str(wp.FullPath)
    wp.Save(nx.BasePart.SaveComponents.TrueValue, nx.BasePart.CloseAfterSave.FalseValue)
    return str(wp.FullPath)


def export_step(output_path: str, part: Any = None) -> str:
    """Export the active work part to a STEP (.stp/.step) file."""
    nx = _require_nx()
    _ = part or work_part()
    session = _session()
    creator = session.DexManager.CreateStepCreator()
    try:
        creator.ExportAs = nx.StepCreator.ExportAsOption.Ap214
        creator.ExportFrom = nx.StepCreator.ExportFromOption.DisplayPart
        creator.OutputFile = str(output_path)
        creator.ObjectTypes.Solids = True
        creator.ObjectTypes.Surfaces = True
        creator.Commit()
    finally:
        creator.Destroy()
    return str(output_path)


def export_stl(
    output_path: str,
    target: Any = None,
    chordal_tol: float = 0.05,
    angular_tol: float = 1.0,
    part: Any = None,
) -> str:
    """Export a body (or all solid bodies in work part) to a binary STL file for 3D printing."""
    nx = _require_nx()
    wp = part or work_part()
    session = _session()
    export_bodies = [target] if target is not None else bodies(part=wp, solid_only=True)
    if not export_bodies:
        raise ValueError("No solid bodies available to export to STL.")

    creator = session.DexManager.CreateStlCreator()
    try:
        creator.OutputType = nx.STLCreator.OutputTypeEnum.Binary
        creator.OutputFile = str(output_path)
        creator.ChordalTol = float(chordal_tol)
        creator.AngularTol = float(angular_tol)
        creator.AutoNormalGen = True
        creator.ExportSelectionBlock.Add(export_bodies)
        creator.Commit()
    finally:
        creator.Destroy()
    return str(output_path)


_COLOR_MAP: Dict[str, int] = {
    "yellow": 6,
    "gold": 6,
    "brass": 31,
    "orange": 78,
    "copper": 103,
    "bronze": 124,
    "walnut": 176,
    "wood": 152,
    "green": 36,
    "cyan": 11,
    "blue": 211,
    "purple": 181,
    "pink": 166,
    "red": 186,
    "white": 1,
    "silver": 130,
    "aluminum": 130,
    "steel": 134,
    "gray": 134,
    "grey": 134,
    "dark_gray": 141,
    "dark_grey": 141,
    "black": 216,
}


def set_color(
    objects: Any,
    color: Any = "steel",
    translucency: int = 0,
) -> int:
    """Set display color (named string like 'brass'/'walnut'/'blue' or NX index 1..216) and translucency (0..100)."""
    _require_nx()
    obj_list = list(objects) if isinstance(objects, (list, tuple, set)) else [objects]
    if not obj_list:
        return 0

    if isinstance(color, int):
        color_id = max(1, min(216, int(color)))
    else:
        key = str(color).strip().lower().replace("-", "_").replace(" ", "_")
        if key not in _COLOR_MAP:
            raise ValueError("Unknown color {!r}. Valid names: {} or int 1..216.".format(color, sorted(_COLOR_MAP.keys())))
        color_id = _COLOR_MAP[key]

    dm = _session().DisplayManager.NewDisplayModification()
    try:
        dm.ApplyToAllFaces = True
        dm.NewColor = color_id
        dm.NewTranslucency = max(0, min(100, int(translucency)))
        dm.Apply(obj_list)
    finally:
        dm.Dispose()
    return len(obj_list)


def mass_properties(
    target: Any = None,
    density_g_cm3: float = 7.85,
    part: Any = None,
) -> Dict[str, Any]:
    """Compute exact surface area (mm^2), volume (mm^3), mass (g), and centroid (mm) for a solid body."""
    b = _resolve_target(target, part=part)
    # UF_MODL_ask_mass_props_3d units=3 -> grams & millimeters; density in g/mm^3 = density_g_cm3 / 1000
    density_g_mm3 = float(density_g_cm3) / 1000.0
    acc_val = [0.99] + [0.0] * 10
    props, _stats = _uf().Modeling.AskMassProps3d(
        [b.Tag], 1, 1, 3, density_g_mm3, 1, acc_val
    )
    return {
        "surface_area_mm2": round(float(props[0]), 3),
        "volume_mm3": round(float(props[1]), 3),
        "mass_g": round(float(props[2]), 3),
        "density_g_cm3": float(density_g_cm3),
        "centroid_mm": [round(float(props[3]), 4), round(float(props[4]), 4), round(float(props[5]), 4)],
    }


# ---------------------------------------------------------------------------
# Sketching Helpers (Native NX Sketch)
# ---------------------------------------------------------------------------


def create_sketch(
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    z: Optional[float] = None,
    name: Optional[str] = None,
    part: Any = None,
) -> Any:
    """Create a native NX Sketch on plane 'XY', 'XZ', or 'YZ' at `origin` (or `z`)."""
    nx = _require_nx()
    wp = part or work_part()
    orig, x_ax, y_ax, _ = _plane_frame(plane=plane, origin=origin, z=z)

    xform = wp.Xforms.CreateXform(
        _pt3(orig),
        _vec3(x_ax),
        _vec3(y_ax),
        nx.SmartObject.UpdateOption.WithinModeling,
        1.0,
    )
    csys = wp.CoordinateSystems.CreateCoordinateSystem(
        xform, nx.SmartObject.UpdateOption.WithinModeling
    )
    sb = wp.Sketches.CreateSimpleSketchInPlaceBuilder()
    try:
        sb.UseWorkPartOrigin = False
        sb.CoordinateSystem = csys
        sketch = sb.Commit()
    finally:
        sb.Destroy()

    if name:
        try:
            sketch.SetName(str(name))
        except Exception:
            pass
    return sketch


def _add_curves_to_sketch(sketch: Any, curves_fn: Any) -> Any:
    nx = _require_nx()
    sketch.Activate(nx.Sketch.ViewReorient.FalseValue)
    try:
        curves = curves_fn()
        for c in curves:
            sketch.AddGeometry(c, nx.Sketch.InferConstraintsOption.InferNoConstraints)
        sketch.Update()
        return curves
    finally:
        sketch.Deactivate(nx.Sketch.ViewReorient.FalseValue, nx.Sketch.UpdateLevel.Model)


def sketch_rect(
    sketch: Any,
    width: float,
    height: float,
    x: float = 0.0,
    y: float = 0.0,
    centered: bool = True,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    z: Optional[float] = None,
    part: Any = None,
) -> List[Any]:
    """Add a 2D rectangle to `sketch` (centered at (x, y), or bottom-left at (x, y) if centered=False)."""
    wp = part or work_part()
    frame = _plane_frame(plane=plane, origin=origin, z=z)
    if centered:
        u0, u1 = float(x) - float(width) / 2.0, float(x) + float(width) / 2.0
        v0, v1 = float(y) - float(height) / 2.0, float(y) + float(height) / 2.0
    else:
        u0, u1 = float(x), float(x) + float(width)
        v0, v1 = float(y), float(y) + float(height)

    corners = [
        _pt3(_local_to_world(frame, u0, v0)),
        _pt3(_local_to_world(frame, u1, v0)),
        _pt3(_local_to_world(frame, u1, v1)),
        _pt3(_local_to_world(frame, u0, v1)),
    ]

    def _build() -> List[Any]:
        return [
            wp.Curves.CreateLine(corners[i], corners[(i + 1) % 4])
            for i in range(4)
        ]

    return _add_curves_to_sketch(sketch, _build)


def sketch_circle(
    sketch: Any,
    diameter: float,
    cx: float = 0.0,
    cy: float = 0.0,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    z: Optional[float] = None,
    part: Any = None,
) -> List[Any]:
    """Add a 2D circle of given `diameter` centered at (cx, cy) to `sketch`."""
    wp = part or work_part()
    frame = _plane_frame(plane=plane, origin=origin, z=z)
    _, x_ax, y_ax, norm = frame
    center = _pt3(_local_to_world(frame, float(cx), float(cy)))
    mat = wp.NXMatrices.Create(_matrix_from_axes(x_ax, y_ax, norm))
    radius = float(diameter) / 2.0

    def _build() -> List[Any]:
        return [wp.Curves.CreateArc(center, mat, radius, 0.0, 2.0 * math.pi)]

    return _add_curves_to_sketch(sketch, _build)


def sketch_polygon(
    sketch: Any,
    points: Sequence[Sequence[float]],
    closed: bool = True,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    z: Optional[float] = None,
    part: Any = None,
) -> List[Any]:
    """Add a 2D polygon/polyline of [(u, v), ...] points to `sketch`."""
    if len(points) < 2:
        raise ValueError("`points` must contain at least 2 (u, v) points.")
    wp = part or work_part()
    frame = _plane_frame(plane=plane, origin=origin, z=z)
    pts3 = [_pt3(_local_to_world(frame, float(p[0]), float(p[1]))) for p in points]

    def _build() -> List[Any]:
        lines = []
        count = len(pts3) if closed else len(pts3) - 1
        for i in range(count):
            a = pts3[i]
            b = pts3[(i + 1) % len(pts3)]
            if abs(a.X - b.X) + abs(a.Y - b.Y) + abs(a.Z - b.Z) < 1e-9:
                continue
            lines.append(wp.Curves.CreateLine(a, b))
        return lines

    return _add_curves_to_sketch(sketch, _build)


def sketch_regular_polygon(
    sketch: Any,
    sides: int,
    radius: Optional[float] = None,
    flat_to_flat: Optional[float] = None,
    cx: float = 0.0,
    cy: float = 0.0,
    angle_deg: float = 0.0,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    z: Optional[float] = None,
    part: Any = None,
) -> List[Any]:
    """Add a regular N-sided polygon (e.g. hex with sides=6, flat_to_flat=13)."""
    n = int(sides)
    if n < 3:
        raise ValueError("`sides` must be >= 3.")
    if radius is None and flat_to_flat is None:
        raise ValueError("Specify either `radius` (circumradius) or `flat_to_flat`.")
    r = float(radius) if radius is not None else (float(flat_to_flat) / 2.0) / math.cos(math.pi / n)
    base_rad = math.radians(float(angle_deg))
    pts = [
        (float(cx) + r * math.cos(base_rad + 2.0 * math.pi * i / n), float(cy) + r * math.sin(base_rad + 2.0 * math.pi * i / n))
        for i in range(n)
    ]
    return sketch_polygon(sketch, pts, closed=True, plane=plane, origin=origin, z=z, part=part)


def sketch_slot(
    sketch: Any,
    length: float,
    width: float,
    cx: float = 0.0,
    cy: float = 0.0,
    angle_deg: float = 0.0,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    z: Optional[float] = None,
    part: Any = None,
) -> List[Any]:
    """Add an obround/stadium slot (`length` = overall length >= `width`) to `sketch`."""
    r = float(width) / 2.0
    if float(length) <= float(width):
        return sketch_circle(sketch, diameter=width, cx=cx, cy=cy, plane=plane, origin=origin, z=z, part=part)

    half_span = (float(length) - float(width)) / 2.0
    rad = math.radians(float(angle_deg))
    cos_a, sin_a = math.cos(rad), math.sin(rad)

    def _rot(u: float, v: float) -> Tuple[float, float]:
        return (float(cx) + u * cos_a - v * sin_a, float(cy) + u * sin_a + v * cos_a)

    wp = part or work_part()
    frame = _plane_frame(plane=plane, origin=origin, z=z)
    _, x_ax, y_ax, norm = frame
    mat = wp.NXMatrices.Create(_matrix_from_axes(x_ax, y_ax, norm))

    c_right = _pt3(_local_to_world(frame, *_rot(half_span, 0.0)))
    c_left = _pt3(_local_to_world(frame, *_rot(-half_span, 0.0)))
    p_tr = _pt3(_local_to_world(frame, *_rot(half_span, r)))
    p_tl = _pt3(_local_to_world(frame, *_rot(-half_span, r)))
    p_bl = _pt3(_local_to_world(frame, *_rot(-half_span, -r)))
    p_br = _pt3(_local_to_world(frame, *_rot(half_span, -r)))

    def _build() -> List[Any]:
        return [
            wp.Curves.CreateLine(p_tl, p_tr),
            wp.Curves.CreateArc(c_right, mat, r, rad - math.pi / 2.0, rad + math.pi / 2.0),
            wp.Curves.CreateLine(p_br, p_bl),
            wp.Curves.CreateArc(c_left, mat, r, rad + math.pi / 2.0, rad + 3.0 * math.pi / 2.0),
        ]

    return _add_curves_to_sketch(sketch, _build)


# ---------------------------------------------------------------------------
# Native Extrude & Revolve
# ---------------------------------------------------------------------------


def extrude_sketch(
    sketch: Any,
    depth: float,
    start: float = 0.0,
    direction: Optional[Sequence[float]] = None,
    plane: str = "XY",
    boolean: str = "create",
    target: Any = None,
    part: Any = None,
) -> Any:
    """Extrude an existing native `sketch` and return the resulting/target solid Body."""
    nx = _require_nx()
    wp = part or work_part()

    if direction is None:
        _, _, _, default_dir = _plane_frame(plane=plane)
        dir_vec = default_dir
    else:
        dir_vec = _unit_vec(direction)

    bool_type = _bool_enum(boolean)
    is_create = str(boolean).strip().lower() == "create"
    target_body = None if is_create else _resolve_target(target, part=wp)

    before_tags = {b.Tag for b in wp.Bodies}
    ext = wp.Features.CreateExtrudeBuilder(nx.Features.Feature.Null)
    try:
        section = wp.Sections.CreateSection(0.00095, 0.001, 0.05)
        ext.Section = section
        ext.AllowSelfIntersectingSection(True)

        curves = [obj for obj in sketch.GetAllGeometry() if isinstance(obj, nx.Curve)]
        if not curves:
            raise ValueError("Sketch '{}' has no curves to extrude.".format(getattr(sketch, "Name", sketch)))
        rule = wp.ScRuleFactory.CreateRuleCurveDumb(curves)
        section.AddToSection(
            [rule],
            nx.NXObject.Null,
            nx.NXObject.Null,
            nx.NXObject.Null,
            nx.Point3d(0.0, 0.0, 0.0),
            nx.Section.Mode.Create,
            False,
        )

        ext.Direction = wp.Directions.CreateDirection(
            nx.Point3d(0.0, 0.0, 0.0),
            _vec3(dir_vec),
            nx.SmartObject.UpdateOption.WithinModeling,
        )
        ext.Limits.StartExtend.Value.RightHandSide = str(start)
        ext.Limits.EndExtend.Value.RightHandSide = str(depth)
        ext.BooleanOperation.Type = bool_type
        if target_body is not None:
            ext.BooleanOperation.SetTargetBodies([target_body])
        ext.Commit()
    finally:
        ext.Destroy()

    if target_body is not None:
        return target_body
    new_bodies = [b for b in wp.Bodies if b.Tag not in before_tags]
    return new_bodies[0] if new_bodies else body(0, part=wp)


def extrude_rect(
    width: float,
    height: float,
    depth: float,
    x: float = 0.0,
    y: float = 0.0,
    z: float = 0.0,
    centered: bool = True,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    start: float = 0.0,
    direction: Optional[Sequence[float]] = None,
    boolean: str = "create",
    target: Any = None,
    name: Optional[str] = None,
    part: Any = None,
) -> Any:
    """Sketch a rectangle and extrude it as a native NX feature. Returns the solid Body."""
    sk = create_sketch(plane=plane, origin=origin, z=z, name=name, part=part)
    sketch_rect(sk, width=width, height=height, x=x, y=y, centered=centered, plane=plane, origin=origin, z=z, part=part)
    return extrude_sketch(sk, depth=depth, start=start, direction=direction, plane=plane, boolean=boolean, target=target, part=part)


def extrude_circle(
    diameter: float,
    depth: float,
    cx: float = 0.0,
    cy: float = 0.0,
    z: float = 0.0,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    start: float = 0.0,
    direction: Optional[Sequence[float]] = None,
    boolean: str = "create",
    target: Any = None,
    name: Optional[str] = None,
    part: Any = None,
) -> Any:
    """Sketch a circle and extrude it as a native NX feature. Returns the solid Body."""
    sk = create_sketch(plane=plane, origin=origin, z=z, name=name, part=part)
    sketch_circle(sk, diameter=diameter, cx=cx, cy=cy, plane=plane, origin=origin, z=z, part=part)
    return extrude_sketch(sk, depth=depth, start=start, direction=direction, plane=plane, boolean=boolean, target=target, part=part)


def extrude_polygon(
    points: Sequence[Sequence[float]],
    depth: float,
    z: float = 0.0,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    start: float = 0.0,
    direction: Optional[Sequence[float]] = None,
    boolean: str = "create",
    target: Any = None,
    name: Optional[str] = None,
    part: Any = None,
) -> Any:
    """Sketch a closed 2D polygon [(u, v), ...] and extrude it as a native NX feature. Returns the solid Body."""
    sk = create_sketch(plane=plane, origin=origin, z=z, name=name, part=part)
    sketch_polygon(sk, points=points, closed=True, plane=plane, origin=origin, z=z, part=part)
    return extrude_sketch(sk, depth=depth, start=start, direction=direction, plane=plane, boolean=boolean, target=target, part=part)


def extrude_slot(
    length: float,
    width: float,
    depth: float,
    cx: float = 0.0,
    cy: float = 0.0,
    z: float = 0.0,
    angle_deg: float = 0.0,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    start: float = 0.0,
    direction: Optional[Sequence[float]] = None,
    boolean: str = "create",
    target: Any = None,
    name: Optional[str] = None,
    part: Any = None,
) -> Any:
    """Sketch an obround slot and extrude it as a native NX feature. Returns the solid Body."""
    sk = create_sketch(plane=plane, origin=origin, z=z, name=name, part=part)
    sketch_slot(sk, length=length, width=width, cx=cx, cy=cy, angle_deg=angle_deg, plane=plane, origin=origin, z=z, part=part)
    return extrude_sketch(sk, depth=depth, start=start, direction=direction, plane=plane, boolean=boolean, target=target, part=part)


def extrude_regular_polygon(
    sides: int,
    depth: float,
    radius: Optional[float] = None,
    flat_to_flat: Optional[float] = None,
    cx: float = 0.0,
    cy: float = 0.0,
    z: float = 0.0,
    angle_deg: float = 0.0,
    plane: str = "XY",
    origin: Optional[Sequence[float]] = None,
    start: float = 0.0,
    direction: Optional[Sequence[float]] = None,
    boolean: str = "create",
    target: Any = None,
    name: Optional[str] = None,
    part: Any = None,
) -> Any:
    """Sketch a regular N-sided polygon (e.g. hex nut/pocket) and extrude it. Returns the solid Body."""
    sk = create_sketch(plane=plane, origin=origin, z=z, name=name, part=part)
    sketch_regular_polygon(
        sk, sides=sides, radius=radius, flat_to_flat=flat_to_flat,
        cx=cx, cy=cy, angle_deg=angle_deg, plane=plane, origin=origin, z=z, part=part,
    )
    return extrude_sketch(sk, depth=depth, start=start, direction=direction, plane=plane, boolean=boolean, target=target, part=part)


def tube(
    path_points: Sequence[Sequence[float]],
    outer_diameter: float,
    inner_diameter: float = 0.0,
    bend_radius: Optional[float] = None,
    boolean: str = "create",
    target: Any = None,
    part: Any = None,
) -> Any:
    """Sweep a circular tube/rod along a 3D polyline `[(x, y, z), ...]`.

    When `path_points` has 3+ points, corners are automatically rounded into
    smooth G1 tangent bends (default `bend_radius = outer_diameter`; pass
    `bend_radius=0` for sharp mitered corners).
    """
    if len(path_points) < 2:
        raise ValueError("`path_points` must have at least 2 3D points.")
    nx = _require_nx()
    wp = part or work_part()

    raw_pts = [(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0) for p in path_points]
    eff_bend = float(outer_diameter) if (bend_radius is None and len(raw_pts) > 2) else float(bend_radius or 0.0)

    def _sub(a: Tuple[float, float, float], b: Tuple[float, float, float]) -> Tuple[float, float, float]:
        return (a[0] - b[0], a[1] - b[1], a[2] - b[2])

    def _add(a: Tuple[float, float, float], b: Tuple[float, float, float]) -> Tuple[float, float, float]:
        return (a[0] + b[0], a[1] + b[1], a[2] + b[2])

    def _scale(a: Tuple[float, float, float], s: float) -> Tuple[float, float, float]:
        return (a[0] * s, a[1] * s, a[2] * s)

    def _dot(a: Tuple[float, float, float], b: Tuple[float, float, float]) -> float:
        return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

    def _norm(a: Tuple[float, float, float]) -> float:
        return math.sqrt(_dot(a, a))

    curves: List[Any] = []
    if len(raw_pts) == 2 or eff_bend <= 0.0:
        pts3 = [_pt3(p) for p in raw_pts]
        curves = [wp.Curves.CreateLine(pts3[i], pts3[i + 1]) for i in range(len(pts3) - 1)]
        start_pt = pts3[0]
        use_single = len(raw_pts) == 2
    else:
        # Build G1-continuous lines + tangent circular bend arcs at every interior vertex
        trim_in: List[Tuple[float, float, float]] = [raw_pts[0]]
        trim_out: List[Tuple[float, float, float]] = [raw_pts[0]]
        arc_specs: List[Optional[Tuple[Tuple[float, float, float], Any, float, float]]] = [None]

        for i in range(1, len(raw_pts) - 1):
            a, b, c = raw_pts[i - 1], raw_pts[i], raw_pts[i + 1]
            v_in = _sub(a, b)
            v_out = _sub(c, b)
            len_in, len_out = _norm(v_in), _norm(v_out)
            if len_in < 1e-6 or len_out < 1e-6:
                trim_in.append(b)
                trim_out.append(b)
                arc_specs.append(None)
                continue
            u = _scale(v_in, 1.0 / len_in)
            v = _scale(v_out, 1.0 / len_out)
            cos_ang = max(-1.0, min(1.0, _dot(u, v)))
            angle = math.acos(cos_ang)
            if angle < 1e-3 or abs(math.pi - angle) < 1e-3:
                trim_in.append(b)
                trim_out.append(b)
                arc_specs.append(None)
                continue
            half = angle / 2.0
            max_trim = 0.45 * min(len_in, len_out)
            t = eff_bend / math.tan(half)
            r = eff_bend
            if t > max_trim:
                t = max_trim
                r = t * math.tan(half)
            p_in = _add(b, _scale(u, t))
            p_out = _add(b, _scale(v, t))
            bisector = _add(u, v)
            bis_u = _scale(bisector, 1.0 / _norm(bisector))
            center = _add(b, _scale(bis_u, r / math.sin(half)))
            x_ax = _unit_vec(_sub(p_in, center))
            z_ax = _unit_vec(_cross(_sub(p_in, center), _sub(p_out, center)))
            y_ax = _unit_vec(_cross(z_ax, x_ax))
            mat = wp.NXMatrices.Create(_matrix_from_axes(x_ax, y_ax, z_ax))
            sweep = math.pi - angle
            trim_in.append(p_in)
            trim_out.append(p_out)
            arc_specs.append((center, mat, r, sweep))

        trim_in.append(raw_pts[-1])
        trim_out.append(raw_pts[-1])
        arc_specs.append(None)

        for i in range(len(raw_pts) - 1):
            p_start = trim_out[i]
            p_end = trim_in[i + 1]
            if _norm(_sub(p_end, p_start)) > 1e-6:
                curves.append(wp.Curves.CreateLine(_pt3(p_start), _pt3(p_end)))
            spec = arc_specs[i + 1]
            if spec is not None:
                c_pt, mat, r, sweep = spec
                curves.append(wp.Curves.CreateArc(_pt3(c_pt), mat, r, 0.0, sweep))

        start_pt = _pt3(raw_pts[0])
        use_single = True

    is_create = str(boolean).strip().lower() == "create"
    target_body = None if is_create else _resolve_target(target, part=wp)
    before_tags = {b.Tag for b in wp.Bodies}

    tb = wp.Features.CreateTubeBuilder(nx.Features.Feature.Null)
    try:
        tb.Tolerance = 0.001
        tb.OuterDiameter.RightHandSide = str(outer_diameter)
        tb.InnerDiameter.RightHandSide = str(inner_diameter)
        tb.OutputOption = (
            nx.Features.TubeBuilder.Output.SingleSegment
            if use_single
            else nx.Features.TubeBuilder.Output.MultipleSegments
        )

        rule = wp.ScRuleFactory.CreateRuleCurveDumb(curves)
        tb.PathSection.AddToSection(
            [rule],
            curves[0],
            nx.NXObject.Null,
            nx.NXObject.Null,
            start_pt,
            nx.Section.Mode.Create,
            False,
        )

        tb.BooleanOption.Type = _bool_enum(boolean)
        if target_body is not None:
            tb.BooleanOption.SetTargetBodies([target_body])
        tb.Commit()
    finally:
        tb.Destroy()

    if target_body is not None:
        return target_body
    new_bodies = [b for b in wp.Bodies if b.Tag not in before_tags]
    return new_bodies[0] if new_bodies else body(0, part=wp)


def loft_sketches(
    sketches: Sequence[Any],
    solid: bool = True,
    part: Any = None,
) -> Any:
    """Loft smoothly through 2+ native `sketches` using NX Through Curves. Returns the created Body."""
    sk_list = list(sketches)
    if len(sk_list) < 2:
        raise ValueError("`loft_sketches` requires at least 2 sketches.")
    nx = _require_nx()
    wp = part or work_part()
    before_tags = {b.Tag for b in wp.Bodies}

    tc = wp.Features.CreateThroughCurvesBuilder(nx.Features.Feature.Null)
    try:
        tc.BodyPreference = (
            nx.Features.ThroughCurvesBuilder.BodyPreferenceTypes.Solid
            if solid
            else nx.Features.ThroughCurvesBuilder.BodyPreferenceTypes.Sheet
        )
        tc.PositionTolerance = 0.001
        tc.TangentTolerance = 0.05

        for sk in sk_list:
            sec = wp.Sections.CreateSection(0.00095, 0.001, 0.05)
            curves = [obj for obj in sk.GetAllGeometry() if isinstance(obj, nx.Curve)]
            if not curves:
                raise ValueError("One of the sketches passed to loft_sketches has no curves.")
            rule = wp.ScRuleFactory.CreateRuleCurveDumb(curves)
            sec.AddToSection(
                [rule],
                nx.NXObject.Null,
                nx.NXObject.Null,
                nx.NXObject.Null,
                nx.Point3d(0.0, 0.0, 0.0),
                nx.Section.Mode.Create,
                False,
            )
            tc.SectionsList.Append(sec)
        tc.Commit()
    finally:
        tc.Destroy()

    new_bodies = [b for b in wp.Bodies if b.Tag not in before_tags]
    return new_bodies[0] if new_bodies else body(0, part=wp)


def revolve_profile(
    points: Sequence[Sequence[float]],
    axis_origin: Sequence[float] = (0.0, 0.0, 0.0),
    axis_dir: Sequence[float] = (0.0, 0.0, 1.0),
    angle_deg: float = 360.0,
    start_angle_deg: float = 0.0,
    plane: str = "XZ",
    origin: Optional[Sequence[float]] = None,
    boolean: str = "create",
    target: Any = None,
    name: Optional[str] = None,
    part: Any = None,
) -> Any:
    """Revolve a closed 2D profile [(r, z), ...] on `plane` ('XZ' by default) around an axis.

    Great for turned shafts, stepped bushings, pulleys, knobs, and bowls.
    Example (stepped pin on Z axis):
      cad.revolve_profile([(0, 0), (15, 0), (15, 10), (8, 10), (8, 30), (0, 30)])
    """
    nx = _require_nx()
    wp = part or work_part()
    sk = create_sketch(plane=plane, origin=origin, name=name, part=wp)
    sketch_polygon(sk, points=points, closed=True, plane=plane, origin=origin, part=wp)

    bool_type = _bool_enum(boolean)
    is_create = str(boolean).strip().lower() == "create"
    target_body = None if is_create else _resolve_target(target, part=wp)

    before_tags = {b.Tag for b in wp.Bodies}
    rev = wp.Features.CreateRevolveBuilder(nx.Features.Feature.Null)
    try:
        section = wp.Sections.CreateSection(0.00095, 0.001, 0.05)
        rev.Section = section
        curves = [obj for obj in sk.GetAllGeometry() if isinstance(obj, nx.Curve)]
        rule = wp.ScRuleFactory.CreateRuleCurveDumb(curves)
        section.AddToSection(
            [rule],
            nx.NXObject.Null,
            nx.NXObject.Null,
            nx.NXObject.Null,
            nx.Point3d(0.0, 0.0, 0.0),
            nx.Section.Mode.Create,
            False,
        )

        ax_pt = wp.Points.CreatePoint(_pt3(axis_origin))
        ax_vec = wp.Directions.CreateDirection(
            _pt3(axis_origin),
            _vec3(_unit_vec(axis_dir)),
            nx.SmartObject.UpdateOption.WithinModeling,
        )
        rev.Axis = wp.Axes.CreateAxis(ax_pt, ax_vec, nx.SmartObject.UpdateOption.WithinModeling)
        rev.Limits.StartExtend.Value.RightHandSide = str(start_angle_deg)
        rev.Limits.EndExtend.Value.RightHandSide = str(angle_deg)
        rev.BooleanOperation.Type = bool_type
        if target_body is not None:
            rev.BooleanOperation.SetTargetBodies([target_body])
        rev.Commit()
    finally:
        rev.Destroy()

    if target_body is not None:
        return target_body
    new_bodies = [b for b in wp.Bodies if b.Tag not in before_tags]
    return new_bodies[0] if new_bodies else body(0, part=wp)


# ---------------------------------------------------------------------------
# Pattern Point Generators & Native Holes (HolePackageBuilder)
# ---------------------------------------------------------------------------


def bolt_circle_points(
    count: int,
    pcd: float,
    z: float = 0.0,
    cx: float = 0.0,
    cy: float = 0.0,
    start_angle_deg: float = 0.0,
) -> List[Tuple[float, float, float]]:
    """Return `count` evenly spaced (x, y, z) points on a bolt circle of pitch circle diameter `pcd`."""
    n = int(count)
    if n < 1:
        raise ValueError("`count` must be >= 1.")
    r = float(pcd) / 2.0
    base = math.radians(float(start_angle_deg))
    return [
        (
            round(float(cx) + r * math.cos(base + 2.0 * math.pi * i / n), 6),
            round(float(cy) + r * math.sin(base + 2.0 * math.pi * i / n), 6),
            float(z),
        )
        for i in range(n)
    ]


def rect_pattern_points(
    dx: float,
    dy: float,
    z: float = 0.0,
    cx: float = 0.0,
    cy: float = 0.0,
) -> List[Tuple[float, float, float]]:
    """Return 4 corner (x, y, z) points spaced by (dx, dy) centered at (cx, cy)."""
    hx, hy = float(dx) / 2.0, float(dy) / 2.0
    return [
        (float(cx) - hx, float(cy) - hy, float(z)),
        (float(cx) + hx, float(cy) - hy, float(z)),
        (float(cx) + hx, float(cy) + hy, float(z)),
        (float(cx) - hx, float(cy) + hy, float(z)),
    ]


def _create_hole_package(
    points: Sequence[Sequence[float]],
    form: str,
    configure_fn: Any,
    depth: Optional[float] = None,
    direction: Sequence[float] = (0.0, 0.0, -1.0),
    start_chamfer: Optional[float] = None,
    end_chamfer: Optional[float] = None,
    target: Any = None,
    part: Any = None,
) -> Any:
    if not points:
        raise ValueError("`points` must contain at least one (x, y, z) hole position.")
    nx = _require_nx()
    wp = part or work_part()
    target_body = _resolve_target(target, part=wp)

    smart_pts = [wp.Points.CreatePoint(_pt3(p)) for p in points]
    dir_u = _unit_vec(direction)
    ref_origin = _pt3(points[0])

    hb = wp.Features.CreateHolePackageBuilder(nx.Features.HolePackage.Null)
    try:
        hb.Tolerance = 0.001
        hb.Type = nx.Features.HolePackageBuilder.Types.GeneralHole
        form_map = {
            "simple": nx.Features.HolePackageBuilder.HoleForms.Simple,
            "counterbored": nx.Features.HolePackageBuilder.HoleForms.Counterbored,
            "countersink": nx.Features.HolePackageBuilder.HoleForms.Countersink,
        }
        hb.GeneralHoleForm = form_map[form]
        configure_fn(hb)

        if depth is None:
            hb.HoleDepthLimitOption = nx.Features.HolePackageBuilder.HoleDepthLimitOptions.ThroughBody
        else:
            hb.HoleDepthLimitOption = nx.Features.HolePackageBuilder.HoleDepthLimitOptions.Value
            if form == "simple":
                hb.GeneralSimpleHoleDepth.RightHandSide = str(depth)
            elif form == "counterbored":
                hb.GeneralCounterboreHoleDepth.RightHandSide = str(depth)
            elif form == "countersink":
                hb.GeneralCountersinkHoleDepth.RightHandSide = str(depth)

        if start_chamfer is not None and float(start_chamfer) > 0:
            hb.CustomStartChamferEnabled = True
            hb.CustomStartChamferOffset.RightHandSide = str(start_chamfer)
            hb.CustomStartChamferAngle.RightHandSide = "45"
        if end_chamfer is not None and float(end_chamfer) > 0:
            hb.CustomEndChamferEnabled = True
            hb.CustomEndChamferOffset.RightHandSide = str(end_chamfer)
            hb.CustomEndChamferAngle.RightHandSide = "45"

        hb.BooleanOperation.Type = nx.GeometricUtilities.BooleanOperation.BooleanType.Subtract
        hb.BooleanOperation.SetTargetBodies([target_body])

        hb.ProjectionDirection.ProjectDirectionMethod = (
            nx.GeometricUtilities.ProjectionOptions.DirectionType.Vector
        )
        hb.ProjectionDirection.ProjectVector = wp.Directions.CreateDirection(
            ref_origin,
            _vec3(dir_u),
            nx.SmartObject.UpdateOption.WithinModeling,
        )

        hb.HolePosition.SetAllowedEntityTypes(nx.Section.AllowTypes.OnlyPoints)
        for pt in smart_pts:
            hb.HolePosition.AddSmartPoint(pt, 0.001)

        return hb.Commit()
    finally:
        hb.Destroy()


def simple_holes(
    points: Sequence[Sequence[float]],
    diameter: float,
    depth: Optional[float] = None,
    direction: Sequence[float] = (0.0, 0.0, -1.0),
    start_chamfer: Optional[float] = None,
    end_chamfer: Optional[float] = None,
    target: Any = None,
    part: Any = None,
) -> Any:
    """Create native NX Simple Hole(s) at `points` (depth=None -> ThroughBody)."""
    def _cfg(hb: Any) -> None:
        hb.GeneralSimpleHoleDiameter.RightHandSide = str(diameter)

    return _create_hole_package(
        points=points,
        form="simple",
        configure_fn=_cfg,
        depth=depth,
        direction=direction,
        start_chamfer=start_chamfer,
        end_chamfer=end_chamfer,
        target=target,
        part=part,
    )


def counterbore_holes(
    points: Sequence[Sequence[float]],
    hole_diameter: float,
    cbore_diameter: float,
    cbore_depth: float,
    depth: Optional[float] = None,
    direction: Sequence[float] = (0.0, 0.0, -1.0),
    start_chamfer: Optional[float] = None,
    target: Any = None,
    part: Any = None,
) -> Any:
    """Create native NX Counterbored Hole(s) at `points` (depth=None -> ThroughBody)."""
    def _cfg(hb: Any) -> None:
        hb.GeneralCounterboreDiameter.RightHandSide = str(cbore_diameter)
        hb.GeneralCounterboreDepth.RightHandSide = str(cbore_depth)
        hb.GeneralCounterboreHoleDiameter.RightHandSide = str(hole_diameter)

    return _create_hole_package(
        points=points,
        form="counterbored",
        configure_fn=_cfg,
        depth=depth,
        direction=direction,
        start_chamfer=start_chamfer,
        target=target,
        part=part,
    )


def countersink_holes(
    points: Sequence[Sequence[float]],
    hole_diameter: float,
    csink_diameter: float,
    csink_angle: float = 90.0,
    depth: Optional[float] = None,
    direction: Sequence[float] = (0.0, 0.0, -1.0),
    target: Any = None,
    part: Any = None,
) -> Any:
    """Create native NX Countersunk Hole(s) at `points` (depth=None -> ThroughBody)."""
    def _cfg(hb: Any) -> None:
        hb.GeneralCountersinkDiameter.RightHandSide = str(csink_diameter)
        hb.GeneralCountersinkAngle.RightHandSide = str(csink_angle)
        hb.GeneralCountersinkHoleDiameter.RightHandSide = str(hole_diameter)

    return _create_hole_package(
        points=points,
        form="countersink",
        configure_fn=_cfg,
        depth=depth,
        direction=direction,
        target=target,
        part=part,
    )


# ---------------------------------------------------------------------------
# Native Dress-Up & Booleans (EdgeBlend, Chamfer, Shell, Boolean)
# ---------------------------------------------------------------------------


def fillet_edges(edges: Sequence[Any], radius: float, part: Any = None) -> Any:
    """Apply a native NX Edge Blend (fillet) of `radius` to `edges`."""
    edge_list = list(edges)
    if not edge_list:
        raise ValueError(
            "fillet_edges received an empty edge list. "
            "Run cad.describe_body() or `python -m nx_proxy inspect-body` to see exact edge coordinates and radii."
        )
    nx = _require_nx()
    wp = part or work_part()
    eb = wp.Features.CreateEdgeBlendBuilder(nx.Features.Feature.Null)
    try:
        sc = wp.ScCollectors.CreateCollector()
        sc.ReplaceRules([wp.ScRuleFactory.CreateRuleEdgeDumb(edge_list)], False)
        eb.AddChainset(sc, str(radius))
        return eb.Commit()
    finally:
        eb.Destroy()


def chamfer_edges(
    edges: Sequence[Any],
    offset: float,
    second_offset: Optional[float] = None,
    angle_deg: Optional[float] = None,
    part: Any = None,
) -> Any:
    """Apply a native NX Chamfer to `edges` (symmetric by default, or asymmetric/offset+angle)."""
    edge_list = list(edges)
    if not edge_list:
        raise ValueError(
            "chamfer_edges received an empty edge list. "
            "Run cad.describe_body() or `python -m nx_proxy inspect-body` to see exact edge coordinates and radii."
        )
    nx = _require_nx()
    wp = part or work_part()
    ch = wp.Features.CreateChamferBuilder(nx.Features.Chamfer.Null)
    try:
        ch.Method = nx.Features.ChamferBuilder.OffsetMethod.EdgesAlongFaces
        if angle_deg is not None:
            ch.Option = nx.Features.ChamferBuilder.ChamferOption.OffsetAndAngle
            ch.FirstOffset = str(offset)
            ch.Angle = str(angle_deg)
        elif second_offset is not None:
            ch.Option = nx.Features.ChamferBuilder.ChamferOption.AsymmetricOffsets
            ch.FirstOffset = str(offset)
            ch.SecondOffset = str(second_offset)
        else:
            ch.Option = nx.Features.ChamferBuilder.ChamferOption.SymmetricOffsets
            ch.FirstOffset = str(offset)

        sc = wp.ScCollectors.CreateCollector()
        sc.ReplaceRules([wp.ScRuleFactory.CreateRuleEdgeDumb(edge_list)], False)
        ch.SmartCollector = sc
        return ch.Commit()
    finally:
        ch.Destroy()


def shell_body(
    thickness: float,
    open_faces: Optional[Sequence[Any]] = None,
    target: Any = None,
    part: Any = None,
) -> Any:
    """Hollow a solid body with wall `thickness`, removing `open_faces` (e.g. cad.find_top_faces())."""
    nx = _require_nx()
    wp = part or work_part()
    target_body = _resolve_target(target, part=wp)

    sb = wp.Features.CreateShellBuilder(nx.Features.Feature.Null)
    try:
        sb.Tolerance = 0.001
        sb.SetDefaultThickness(str(thickness))
        sb.Body = target_body
        if open_faces:
            faces_list = list(open_faces)
            sc = wp.ScCollectors.CreateCollector()
            sc.ReplaceRules([wp.ScRuleFactory.CreateRuleFaceDumb(faces_list)], False)
            sb.RemovedFacesCollector = sc
        return sb.Commit()
    finally:
        sb.Destroy()


def _boolean_bodies(operation: str, target: Any, tools: Sequence[Any], part: Any = None) -> Any:
    nx = _require_nx()
    wp = part or work_part()
    tool_list = list(tools) if isinstance(tools, (list, tuple, set)) else [tools]
    if not tool_list:
        raise ValueError("Boolean operation requires at least one tool body.")
    op_map = {
        "unite": nx.Features.Feature.BooleanType.Unite,
        "subtract": nx.Features.Feature.BooleanType.Subtract,
        "intersect": nx.Features.Feature.BooleanType.Intersect,
    }
    bb = wp.Features.CreateBooleanBuilderUsingCollector(nx.Features.BooleanFeature.Null)
    try:
        bb.Operation = op_map[operation]
        t_sc = wp.ScCollectors.CreateCollector()
        t_sc.ReplaceRules([wp.ScRuleFactory.CreateRuleBodyDumb([target])], False)
        tool_sc = wp.ScCollectors.CreateCollector()
        tool_sc.ReplaceRules([wp.ScRuleFactory.CreateRuleBodyDumb(tool_list)], False)
        bb.TargetBodyCollector = t_sc
        bb.ToolBodyCollector = tool_sc
        return bb.Commit()
    finally:
        bb.Destroy()


def boolean_unite(target: Any, tools: Sequence[Any], part: Any = None) -> Any:
    return _boolean_bodies("unite", target, tools, part=part)


def boolean_subtract(target: Any, tools: Sequence[Any], part: Any = None) -> Any:
    return _boolean_bodies("subtract", target, tools, part=part)


def boolean_intersect(target: Any, tools: Sequence[Any], part: Any = None) -> Any:
    return _boolean_bodies("intersect", target, tools, part=part)


def _set_collector_rules(builder: Any, attr_name: str, rules: Sequence[Any], wp: Any) -> Any:
    """Populate an NX ScCollector property whether it is pre-allocated (read-only) or None (writable)."""
    existing = getattr(builder, attr_name, None)
    if existing is not None:
        existing.ReplaceRules(list(rules), False)
        return existing
    sc = wp.ScCollectors.CreateCollector()
    sc.ReplaceRules(list(rules), False)
    setattr(builder, attr_name, sc)
    return sc


def offset_faces(faces: Sequence[Any], distance: float, part: Any = None) -> Any:
    """Offset (push/pull) one or more faces by `distance` (positive = outward, negative = inward)."""
    face_list = list(faces) if isinstance(faces, (list, tuple, set)) else [faces]
    if not face_list:
        raise ValueError("offset_faces received an empty face list.")
    nx = _require_nx()
    wp = part or work_part()
    ob = wp.Features.CreateOffsetFaceBuilder(nx.Features.Feature.Null)
    try:
        dist_val = float(distance)
        ob.Distance.RightHandSide = str(abs(dist_val))
        ob.Direction = dist_val < 0.0
        _set_collector_rules(ob, "FaceCollector", [wp.ScRuleFactory.CreateRuleFaceDumb(face_list)], wp)
        return ob.Commit()
    finally:
        ob.Destroy()


def mirror_body(
    target: Any = None,
    plane: str = "YZ",
    origin: Sequence[float] = (0.0, 0.0, 0.0),
    unite: bool = False,
    part: Any = None,
) -> Any:
    """Mirror a solid body across plane 'XY', 'XZ', or 'YZ' passing through `origin`.

    Returns the mirrored Body (or the united original Body when unite=True).
    """
    nx = _require_nx()
    wp = part or work_part()
    src_body = _resolve_target(target, part=wp)
    orig, x_ax, y_ax, norm = _plane_frame(plane=plane, origin=origin)
    before_tags = {b.Tag for b in wp.Bodies}

    datum_plane = wp.Datums.CreateFixedDatumPlane(_pt3(orig), _matrix_from_axes(x_ax, y_ax, norm))
    mb = wp.Features.CreateMirrorBodyBuilder(nx.Features.Feature.Null)
    try:
        mb.Associative = True
        mb.Plane.Value = datum_plane
        _set_collector_rules(mb, "MirrorBodyCollector", [wp.ScRuleFactory.CreateRuleBodyDumb([src_body])], wp)
        mb.Commit()
    finally:
        mb.Destroy()

    new_bodies = [b for b in wp.Bodies if b.Tag not in before_tags]
    if unite and new_bodies:
        boolean_unite(src_body, new_bodies, part=wp)
        return src_body
    return new_bodies[0] if new_bodies else src_body


def move_body(
    target: Any = None,
    translate: Optional[Sequence[float]] = None,
    rotate_axis: Optional[Sequence[float]] = None,
    rotate_origin: Sequence[float] = (0.0, 0.0, 0.0),
    rotate_deg: float = 0.0,
    copy: bool = False,
    part: Any = None,
) -> Any:
    """Translate and/or rotate a body (in-place by default, or creating a copy when copy=True)."""
    nx = _require_nx()
    wp = part or work_part()
    src_body = _resolve_target(target, part=wp)
    active_body = src_body

    do_translate = translate is not None and any(abs(float(v)) > 1e-9 for v in translate)
    do_rotate = rotate_axis is not None and abs(float(rotate_deg)) > 1e-9

    if do_translate:
        before_tags = {b.Tag for b in wp.Bodies}
        mo = wp.BaseFeatures.CreateMoveObjectBuilder(nx.Features.MoveObject.Null)
        try:
            mo.ObjectToMoveObject.Add(active_body)
            mo.MoveObjectResult = (
                nx.Features.MoveObjectBuilder.MoveObjectResultOptions.CopyOriginal
                if copy
                else nx.Features.MoveObjectBuilder.MoveObjectResultOptions.MoveOriginal
            )
            mo.TransformMotion.Option = nx.GeometricUtilities.ModlMotion.Options.DeltaXyz
            mo.TransformMotion.DeltaXc.RightHandSide = str(float(translate[0]))
            mo.TransformMotion.DeltaYc.RightHandSide = str(float(translate[1]))
            mo.TransformMotion.DeltaZc.RightHandSide = str(float(translate[2]))
            mo.Commit()
        finally:
            mo.Destroy()
        if copy:
            new_bodies = [b for b in wp.Bodies if b.Tag not in before_tags]
            if new_bodies:
                active_body = new_bodies[0]
            copy = False  # Don't duplicate twice if both translate & rotate are requested

    if do_rotate:
        before_tags = {b.Tag for b in wp.Bodies}
        mo = wp.BaseFeatures.CreateMoveObjectBuilder(nx.Features.MoveObject.Null)
        try:
            mo.ObjectToMoveObject.Add(active_body)
            mo.MoveObjectResult = (
                nx.Features.MoveObjectBuilder.MoveObjectResultOptions.CopyOriginal
                if copy
                else nx.Features.MoveObjectBuilder.MoveObjectResultOptions.MoveOriginal
            )
            mo.TransformMotion.Option = nx.GeometricUtilities.ModlMotion.Options.Angle
            ax_pt = wp.Points.CreatePoint(_pt3(rotate_origin))
            ax_dir = wp.Directions.CreateDirection(
                _pt3(rotate_origin),
                _vec3(_unit_vec(rotate_axis)),
                nx.SmartObject.UpdateOption.WithinModeling,
            )
            mo.TransformMotion.AngularAxis = wp.Axes.CreateAxis(
                ax_pt, ax_dir, nx.SmartObject.UpdateOption.WithinModeling
            )
            mo.TransformMotion.Angle.RightHandSide = str(float(rotate_deg))
            mo.Commit()
        finally:
            mo.Destroy()
        if copy:
            new_bodies = [b for b in wp.Bodies if b.Tag not in before_tags]
            if new_bodies:
                active_body = new_bodies[0]

    return active_body


def pattern_linear(
    target: Any = None,
    count_x: int = 2,
    pitch_x: float = 20.0,
    dir_x: Sequence[float] = (1.0, 0.0, 0.0),
    count_y: int = 1,
    pitch_y: float = 0.0,
    dir_y: Sequence[float] = (0.0, 1.0, 0.0),
    unite_with: Any = None,
    part: Any = None,
) -> List[Any]:
    """Create a 1D or 2D linear pattern of a body using native Pattern Geometry.

    Returns the list of newly created bodies (or `[unite_with]` if `unite_with` is given).
    """
    nx = _require_nx()
    wp = part or work_part()
    src_body = _resolve_target(target, part=wp)
    before_tags = {b.Tag for b in wp.Bodies}

    pg = wp.Features.CreatePatternGeometryBuilder(nx.Features.PatternGeometry.Null)
    try:
        pg.IsAssociative = True
        pg.GeometryToPattern.Add(src_body)
        ps = pg.PatternService
        ps.PatternType = nx.GeometricUtilities.PatternDefinition.PatternEnum.Linear

        rect = ps.RectangularDefinition
        rect.XDirection = wp.Directions.CreateDirection(
            nx.Point3d(0.0, 0.0, 0.0),
            _vec3(_unit_vec(dir_x)),
            nx.SmartObject.UpdateOption.WithinModeling,
        )
        rect.XSpacing.SpaceType = nx.GeometricUtilities.PatternSpacing.SpacingType.Pitch
        rect.XSpacing.NCopies.RightHandSide = str(int(count_x))
        rect.XSpacing.PitchDistance.RightHandSide = str(float(pitch_x))

        if int(count_y) > 1:
            rect.UseYDirectionToggle = True
            rect.YDirection = wp.Directions.CreateDirection(
                nx.Point3d(0.0, 0.0, 0.0),
                _vec3(_unit_vec(dir_y)),
                nx.SmartObject.UpdateOption.WithinModeling,
            )
            rect.YSpacing.SpaceType = nx.GeometricUtilities.PatternSpacing.SpacingType.Pitch
            rect.YSpacing.NCopies.RightHandSide = str(int(count_y))
            rect.YSpacing.PitchDistance.RightHandSide = str(float(pitch_y))
        pg.Commit()
    finally:
        pg.Destroy()

    new_bodies = [b for b in wp.Bodies if b.Tag not in before_tags]
    if unite_with is not None and new_bodies:
        boolean_unite(unite_with, new_bodies, part=wp)
        return [unite_with]
    return new_bodies


def pattern_circular(
    target: Any = None,
    count: int = 4,
    axis_origin: Sequence[float] = (0.0, 0.0, 0.0),
    axis_dir: Sequence[float] = (0.0, 0.0, 1.0),
    span_deg: float = 360.0,
    pitch_deg: Optional[float] = None,
    unite_with: Any = None,
    part: Any = None,
) -> List[Any]:
    """Create a circular pattern of a body around an axis using native Pattern Geometry.

    Returns the list of newly created bodies (or `[unite_with]` if `unite_with` is given).
    """
    nx = _require_nx()
    wp = part or work_part()
    src_body = _resolve_target(target, part=wp)
    before_tags = {b.Tag for b in wp.Bodies}

    pg = wp.Features.CreatePatternGeometryBuilder(nx.Features.PatternGeometry.Null)
    try:
        pg.IsAssociative = True
        pg.GeometryToPattern.Add(src_body)
        ps = pg.PatternService
        ps.PatternType = nx.GeometricUtilities.PatternDefinition.PatternEnum.Circular

        circ = ps.CircularDefinition
        ax_pt = wp.Points.CreatePoint(_pt3(axis_origin))
        ax_dir = wp.Directions.CreateDirection(
            _pt3(axis_origin),
            _vec3(_unit_vec(axis_dir)),
            nx.SmartObject.UpdateOption.WithinModeling,
        )
        circ.RotationAxis = wp.Axes.CreateAxis(ax_pt, ax_dir, nx.SmartObject.UpdateOption.WithinModeling)

        ang = circ.AngularSpacing
        ang.NCopies.RightHandSide = str(int(count))
        if pitch_deg is not None:
            ang.SpaceType = nx.GeometricUtilities.PatternSpacing.SpacingType.Pitch
            ang.PitchAngle.RightHandSide = str(float(pitch_deg))
        else:
            ang.SpaceType = nx.GeometricUtilities.PatternSpacing.SpacingType.Pitch
            ang.PitchAngle.RightHandSide = str(float(span_deg) / float(count))
        pg.Commit()
    finally:
        pg.Destroy()

    new_bodies = [b for b in wp.Bodies if b.Tag not in before_tags]
    if unite_with is not None and new_bodies:
        boolean_unite(unite_with, new_bodies, part=wp)
        return [unite_with]
    return new_bodies


# ---------------------------------------------------------------------------
# Smart Geometry Queries & Body Inspection (No Vector Math Needed!)
# ---------------------------------------------------------------------------


def bounding_box(target: Any = None, part: Any = None) -> Dict[str, float]:
    """Return axis-aligned bounding box of a body: xmin/ymin/zmin/xmax/ymax/zmax/dx/dy/dz."""
    b = _resolve_target(target, part=part)
    box = _uf().ModlGeneral.AskBoundingBox(b.Tag)
    xmin, ymin, zmin, xmax, ymax, zmax = [float(v) for v in box]
    return {
        "xmin": round(xmin, 4),
        "ymin": round(ymin, 4),
        "zmin": round(zmin, 4),
        "xmax": round(xmax, 4),
        "ymax": round(ymax, 4),
        "zmax": round(zmax, 4),
        "dx": round(xmax - xmin, 4),
        "dy": round(ymax - ymin, 4),
        "dz": round(zmax - zmin, 4),
    }


def _edge_arc_info(edge: Any) -> Optional[Dict[str, Any]]:
    nx = _require_nx()
    if edge.SolidEdgeType != nx.Edge.EdgeType.Circular:
        return None
    try:
        uf = _uf()
        ev = uf.Eval.Initialize(edge.Tag)
        arc = uf.Eval.AskArc(ev)
        c = [float(v) for v in arc.Center]
        return {
            "center": [round(c[0], 4), round(c[1], 4), round(c[2], 4)],
            "radius": round(float(arc.Radius), 4),
            "z": round(c[2], 4),
        }
    except Exception:
        try:
            p1, _ = edge.GetVertices()
            return {
                "center": [0.0, 0.0, round(p1.Z, 4)],
                "radius": round(math.hypot(p1.X, p1.Y), 4),
                "z": round(p1.Z, 4),
            }
        except Exception:
            return None


def _face_info(face: Any) -> Dict[str, Any]:
    uf = _uf()
    ftype = str(face.SolidFaceType)
    info: Dict[str, Any] = {"tag": face.Tag, "type": ftype}
    try:
        data = uf.Modeling.AskFaceData(face.Tag)
        # [type, point[3], dir[3], box[6], radius, rad_data, norm_dir]
        # Note: for planar faces, dir[3] is already the outward face normal.
        pt = [round(float(v), 4) for v in data[1]]
        direction = [round(float(v), 4) for v in data[2]]
        info["point"] = pt
        info["normal"] = direction
        info["bbox"] = [round(float(v), 4) for v in data[3]]
        if float(data[4]) > 0:
            info["radius"] = round(float(data[4]), 4)
    except Exception:
        pass
    return info


def describe_body(target: Any = None, part: Any = None, max_items: int = 40) -> Dict[str, Any]:
    """Return a compact geometric summary of a body (bbox, planar faces, circular & vertical edges).

    Call this before filleting/chamfering/shelling so you know exact face Z-levels
    and circular edge (center, z, radius) coordinates without guessing.
    """
    nx = _require_nx()
    b = _resolve_target(target, part=part)
    bbox = bounding_box(b, part=part)

    planar_faces: List[Dict[str, Any]] = []
    cylindrical_faces: List[Dict[str, Any]] = []
    for f in b.GetFaces():
        fi = _face_info(f)
        if f.SolidFaceType == nx.Face.FaceType.Planar and len(planar_faces) < max_items:
            planar_faces.append(
                {
                    "tag": fi["tag"],
                    "normal": fi.get("normal"),
                    "point": fi.get("point"),
                }
            )
        elif f.SolidFaceType == nx.Face.FaceType.Cylindrical and len(cylindrical_faces) < max_items:
            cylindrical_faces.append(
                {
                    "tag": fi["tag"],
                    "axis": fi.get("normal"),
                    "point": fi.get("point"),
                    "radius": fi.get("radius"),
                }
            )

    circular_edges: List[Dict[str, Any]] = []
    vertical_edges: List[Dict[str, Any]] = []
    for e in b.GetEdges():
        if e.SolidEdgeType == nx.Edge.EdgeType.Circular and len(circular_edges) < max_items:
            ai = _edge_arc_info(e)
            if ai:
                ai["tag"] = e.Tag
                circular_edges.append(ai)
        elif e.SolidEdgeType == nx.Edge.EdgeType.Linear and len(vertical_edges) < max_items:
            try:
                p1, p2 = e.GetVertices()
                if abs(p1.X - p2.X) < 0.05 and abs(p1.Y - p2.Y) < 0.05 and abs(p1.Z - p2.Z) > 0.05:
                    vertical_edges.append(
                        {
                            "tag": e.Tag,
                            "x": round(p1.X, 4),
                            "y": round(p1.Y, 4),
                            "z_min": round(min(p1.Z, p2.Z), 4),
                            "z_max": round(max(p1.Z, p2.Z), 4),
                            "length": round(abs(p1.Z - p2.Z), 4),
                        }
                    )
            except Exception:
                pass

    return {
        "body_tag": b.Tag,
        "journal_id": getattr(b, "JournalIdentifier", ""),
        "bbox": bbox,
        "counts": {
            "faces": len(b.GetFaces()),
            "edges": len(b.GetEdges()),
        },
        "planar_faces": planar_faces,
        "cylindrical_faces": cylindrical_faces,
        "circular_edges": circular_edges,
        "vertical_edges": vertical_edges,
    }


def find_vertical_edges(
    target: Any = None,
    z_min: Optional[float] = None,
    z_max: Optional[float] = None,
    x: Optional[float] = None,
    y: Optional[float] = None,
    x_abs: Optional[float] = None,
    y_abs: Optional[float] = None,
    length: Optional[float] = None,
    tol: float = 0.25,
    part: Any = None,
) -> List[Any]:
    """Find linear vertical (Z-aligned) edges on `target` body matching optional coordinate filters."""
    nx = _require_nx()
    b = _resolve_target(target, part=part)
    matched = []
    for e in b.GetEdges():
        if e.SolidEdgeType != nx.Edge.EdgeType.Linear:
            continue
        p1, p2 = e.GetVertices()
        if abs(p1.X - p2.X) > tol or abs(p1.Y - p2.Y) > tol:
            continue
        ez_min, ez_max = min(p1.Z, p2.Z), max(p1.Z, p2.Z)
        elen = ez_max - ez_min
        if elen <= tol:
            continue
        if z_min is not None and abs(ez_min - float(z_min)) > tol:
            continue
        if z_max is not None and abs(ez_max - float(z_max)) > tol:
            continue
        if length is not None and abs(elen - float(length)) > tol:
            continue
        if x is not None and abs(p1.X - float(x)) > tol:
            continue
        if y is not None and abs(p1.Y - float(y)) > tol:
            continue
        if x_abs is not None and abs(abs(p1.X) - float(x_abs)) > tol:
            continue
        if y_abs is not None and abs(abs(p1.Y) - float(y_abs)) > tol:
            continue
        matched.append(e)
    return matched


def find_circular_edges(
    target: Any = None,
    z: Optional[float] = None,
    radius: Optional[float] = None,
    cx: Optional[float] = None,
    cy: Optional[float] = None,
    tol: float = 0.25,
    part: Any = None,
) -> List[Any]:
    """Find circular edges on `target` body matching optional z, radius, cx, cy."""
    nx = _require_nx()
    b = _resolve_target(target, part=part)
    matched = []
    for e in b.GetEdges():
        if e.SolidEdgeType != nx.Edge.EdgeType.Circular:
            continue
        ai = _edge_arc_info(e)
        if not ai:
            continue
        ecx, ecy, ecz = ai["center"]
        if z is not None and abs(ecz - float(z)) > tol:
            continue
        if radius is not None and abs(ai["radius"] - float(radius)) > tol:
            continue
        if cx is not None and abs(ecx - float(cx)) > tol:
            continue
        if cy is not None and abs(ecy - float(cy)) > tol:
            continue
        matched.append(e)
    return matched


def find_edges_at_z(
    target: Any = None,
    z: float = 0.0,
    edge_type: Optional[str] = None,
    tol: float = 0.25,
    part: Any = None,
) -> List[Any]:
    """Find all edges lying entirely on plane Z = `z` (optional edge_type: 'linear' or 'circular')."""
    nx = _require_nx()
    b = _resolve_target(target, part=part)
    want = str(edge_type).strip().lower() if edge_type else None
    matched = []
    for e in b.GetEdges():
        if want == "linear" and e.SolidEdgeType != nx.Edge.EdgeType.Linear:
            continue
        if want == "circular" and e.SolidEdgeType != nx.Edge.EdgeType.Circular:
            continue
        if e.SolidEdgeType == nx.Edge.EdgeType.Circular:
            ai = _edge_arc_info(e)
            if ai and abs(ai["center"][2] - float(z)) <= tol:
                matched.append(e)
        else:
            try:
                p1, p2 = e.GetVertices()
                if abs(p1.Z - float(z)) <= tol and abs(p2.Z - float(z)) <= tol:
                    matched.append(e)
            except Exception:
                pass
    return matched


def find_planar_faces(
    target: Any = None,
    normal: Optional[Sequence[float]] = None,
    z: Optional[float] = None,
    x: Optional[float] = None,
    y: Optional[float] = None,
    tol: float = 0.25,
    part: Any = None,
) -> List[Any]:
    """Find planar faces on `target` matching optional outward `normal` and/or coordinate `x`/`y`/`z`."""
    nx = _require_nx()
    b = _resolve_target(target, part=part)
    want_n = _unit_vec(normal) if normal is not None else None
    matched = []
    for f in b.GetFaces():
        if f.SolidFaceType != nx.Face.FaceType.Planar:
            continue
        fi = _face_info(f)
        fn = fi.get("normal")
        fp = fi.get("point")
        if want_n is not None:
            if not fn:
                continue
            dot = fn[0] * want_n[0] + fn[1] * want_n[1] + fn[2] * want_n[2]
            if dot < 0.98:
                continue
        if fp:
            if z is not None and abs(fp[2] - float(z)) > tol:
                continue
            if x is not None and abs(fp[0] - float(x)) > tol:
                continue
            if y is not None and abs(fp[1] - float(y)) > tol:
                continue
        matched.append(f)
    return matched


def find_top_faces(target: Any = None, tol: float = 0.25, part: Any = None) -> List[Any]:
    """Find planar faces on the very top (Z = zmax, normal +Z) of `target` body."""
    b = _resolve_target(target, part=part)
    bb = bounding_box(b, part=part)
    return find_planar_faces(b, normal=(0, 0, 1), z=bb["zmax"], tol=tol, part=part)


def find_bottom_faces(target: Any = None, tol: float = 0.25, part: Any = None) -> List[Any]:
    """Find planar faces on the very bottom (Z = zmin, normal -Z) of `target` body."""
    b = _resolve_target(target, part=part)
    bb = bounding_box(b, part=part)
    return find_planar_faces(b, normal=(0, 0, -1), z=bb["zmin"], tol=tol, part=part)


def find_side_faces(target: Any = None, side: str = "+X", tol: float = 0.25, part: Any = None) -> List[Any]:
    """Find outer planar faces on side '+X', '-X', '+Y', '-Y', '+Z', or '-Z' of `target` body."""
    b = _resolve_target(target, part=part)
    bb = bounding_box(b, part=part)
    key = str(side).strip().upper()
    if key == "+X":
        return find_planar_faces(b, normal=(1, 0, 0), x=bb["xmax"], tol=tol, part=part)
    if key == "-X":
        return find_planar_faces(b, normal=(-1, 0, 0), x=bb["xmin"], tol=tol, part=part)
    if key == "+Y":
        return find_planar_faces(b, normal=(0, 1, 0), y=bb["ymax"], tol=tol, part=part)
    if key == "-Y":
        return find_planar_faces(b, normal=(0, -1, 0), y=bb["ymin"], tol=tol, part=part)
    if key == "+Z":
        return find_planar_faces(b, normal=(0, 0, 1), z=bb["zmax"], tol=tol, part=part)
    if key == "-Z":
        return find_planar_faces(b, normal=(0, 0, -1), z=bb["zmin"], tol=tol, part=part)
    raise ValueError("`side` must be one of '+X', '-X', '+Y', '-Y', '+Z', '-Z', got: {!r}".format(side))


def find_cylindrical_faces(
    target: Any = None,
    radius: Optional[float] = None,
    cx: Optional[float] = None,
    cy: Optional[float] = None,
    tol: float = 0.25,
    part: Any = None,
) -> List[Any]:
    """Find cylindrical faces on `target` matching optional `radius`, `cx`, `cy`."""
    nx = _require_nx()
    b = _resolve_target(target, part=part)
    matched = []
    for f in b.GetFaces():
        if f.SolidFaceType != nx.Face.FaceType.Cylindrical:
            continue
        fi = _face_info(f)
        if radius is not None:
            fr = fi.get("radius")
            if fr is None or abs(fr - float(radius)) > tol:
                continue
        fp = fi.get("point")
        if fp:
            if cx is not None and abs(fp[0] - float(cx)) > tol:
                continue
            if cy is not None and abs(fp[1] - float(cy)) > tol:
                continue
        matched.append(f)
    return matched


def find_edges_on_face(face: Any, edge_type: Optional[str] = None) -> List[Any]:
    """Return all edges bounding `face` (optional edge_type: 'linear' or 'circular')."""
    nx = _require_nx()
    want = str(edge_type).strip().lower() if edge_type else None
    matched = []
    for e in face.GetEdges():
        if want == "linear" and e.SolidEdgeType != nx.Edge.EdgeType.Linear:
            continue
        if want == "circular" and e.SolidEdgeType != nx.Edge.EdgeType.Circular:
            continue
        matched.append(e)
    return matched


def find_horizontal_edges(
    target: Any = None,
    z: Optional[float] = None,
    length: Optional[float] = None,
    tol: float = 0.25,
    part: Any = None,
) -> List[Any]:
    """Find linear horizontal edges (constant Z) matching optional `z` and `length`."""
    nx = _require_nx()
    b = _resolve_target(target, part=part)
    matched = []
    for e in b.GetEdges():
        if e.SolidEdgeType != nx.Edge.EdgeType.Linear:
            continue
        p1, p2 = e.GetVertices()
        if abs(p1.Z - p2.Z) > tol:
            continue
        if z is not None and abs(p1.Z - float(z)) > tol:
            continue
        elen = math.hypot(p2.X - p1.X, p2.Y - p1.Y)
        if length is not None and abs(elen - float(length)) > tol:
            continue
        matched.append(e)
    return matched


# ---------------------------------------------------------------------------
# Compact Cheat-Sheet Generator (for `python -m nx_proxy api`)
# ---------------------------------------------------------------------------

API_CHEATSHEET = """nx_proxy.cad Quick Reference (import with `from nx_proxy import cad`)
======================================================================
All helpers create NATIVE NX features (Sketch, Extrude, Revolve, Loft/ThroughCurves,
Tube, HolePackage, EdgeBlend, Chamfer, Shell, OffsetFace, MirrorBody, MoveObject,
PatternGeometry, Boolean) and auto-destroy builders cleanly.
Use plain Python tuples for points/vectors and lowercase strings for booleans:
  boolean = "create" | "unite" | "subtract" | "intersect"
  plane   = "XY" | "XZ" | "YZ"

PART, APPEARANCE, MEASUREMENT & EXPORT:
  cad.new_part(name="part", units="mm", directory=None) -> Part
  cad.work_part() -> Part
  cad.bodies(solid_only=True) -> list[Body]
  cad.body(index=0) -> Body
  cad.set_expression(name, value, units=None) -> Expression
  cad.set_color(objects, color="steel", translucency=0)  # brass, walnut, wood, steel, aluminum, red, blue, ... or 1..216
  cad.mass_properties(target=None, density_g_cm3=7.85) -> {surface_area_mm2, volume_mm3, mass_g, centroid_mm}
  cad.finish_view(view="isometric", hide_sketches=True)
  cad.save_part(path=None) -> str
  cad.export_step(output_path) -> str
  cad.export_stl(output_path, target=None, chordal_tol=0.05, angular_tol=1.0) -> str

EXTRUDE, REVOLVE, LOFT & TUBE (all return the solid Body):
  cad.extrude_rect(width, height, depth, x=0, y=0, z=0, centered=True, plane="XY", origin=None, start=0, direction=None, boolean="create", target=None, name=None)
  cad.extrude_circle(diameter, depth, cx=0, cy=0, z=0, plane="XY", origin=None, start=0, direction=None, boolean="create", target=None, name=None)
  cad.extrude_polygon(points, depth, z=0, plane="XY", origin=None, start=0, direction=None, boolean="create", target=None, name=None)
  cad.extrude_regular_polygon(sides, depth, radius=None, flat_to_flat=None, cx=0, cy=0, z=0, angle_deg=0, plane="XY", boolean="create", target=None)
  cad.extrude_slot(length, width, depth, cx=0, cy=0, z=0, angle_deg=0, plane="XY", origin=None, start=0, direction=None, boolean="create", target=None, name=None)
  cad.revolve_profile(points, axis_origin=(0,0,0), axis_dir=(0,0,1), angle_deg=360, plane="XZ", boolean="create", target=None, name=None)
  cad.loft_sketches(sketches, solid=True) -> Body
  cad.tube(path_points, outer_diameter, inner_diameter=0.0, boolean="create", target=None) -> Body

CUSTOM SKETCHES:
  sk = cad.create_sketch(plane="XY", origin=None, z=0, name=None)
  cad.sketch_rect(sk, width, height, x=0, y=0, centered=True, plane="XY", z=0)
  cad.sketch_circle(sk, diameter, cx=0, cy=0, plane="XY", z=0)
  cad.sketch_polygon(sk, [(u, v), ...], closed=True, plane="XY", z=0)
  cad.sketch_regular_polygon(sk, sides, radius=None, flat_to_flat=None, cx=0, cy=0, angle_deg=0, plane="XY", z=0)
  cad.sketch_slot(sk, length, width, cx=0, cy=0, angle_deg=0, plane="XY", z=0)
  cad.extrude_sketch(sk, depth, start=0, direction=None, plane="XY", boolean="create", target=None)

NATIVE HOLES (HolePackage — depth=None means ThroughBody):
  cad.bolt_circle_points(count, pcd, z=0, cx=0, cy=0, start_angle_deg=0) -> [(x,y,z), ...]
  cad.rect_pattern_points(dx, dy, z=0, cx=0, cy=0) -> [(x,y,z), ...]
  cad.simple_holes(points, diameter, depth=None, direction=(0,0,-1), start_chamfer=None, end_chamfer=None, target=None)
  cad.counterbore_holes(points, hole_diameter, cbore_diameter, cbore_depth, depth=None, direction=(0,0,-1), start_chamfer=None, target=None)
  cad.countersink_holes(points, hole_diameter, csink_diameter, csink_angle=90, depth=None, direction=(0,0,-1), target=None)

FILLETS, CHAMFERS, SHELL, OFFSET, PATTERNS, MIRROR, MOVE & BOOLEANS:
  cad.fillet_edges(edges, radius)
  cad.chamfer_edges(edges, offset, second_offset=None, angle_deg=None)
  cad.shell_body(thickness, open_faces=None, target=None)
  cad.offset_faces(faces, distance)
  cad.mirror_body(target=None, plane="YZ", origin=(0,0,0), unite=False) -> Body
  cad.move_body(target=None, translate=None, rotate_axis=None, rotate_origin=(0,0,0), rotate_deg=0, copy=False) -> Body
  cad.pattern_linear(target=None, count_x=2, pitch_x=20, dir_x=(1,0,0), count_y=1, pitch_y=0, dir_y=(0,1,0), unite_with=None) -> list[Body]
  cad.pattern_circular(target=None, count=4, axis_origin=(0,0,0), axis_dir=(0,0,1), span_deg=360, pitch_deg=None, unite_with=None) -> list[Body]
  cad.boolean_unite(target, tools) / cad.boolean_subtract(target, tools) / cad.boolean_intersect(target, tools)

GEOMETRY FINDERS & INSPECTION:
  cad.bounding_box(target=None) -> {xmin,ymin,zmin,xmax,ymax,zmax,dx,dy,dz}
  cad.describe_body(target=None) -> {bbox, planar_faces, cylindrical_faces, circular_edges, vertical_edges}
  cad.find_vertical_edges(target=None, z_min=None, z_max=None, x=None, y=None, x_abs=None, y_abs=None, length=None)
  cad.find_horizontal_edges(target=None, z=None, length=None)
  cad.find_circular_edges(target=None, z=None, radius=None, cx=None, cy=None)
  cad.find_edges_at_z(target=None, z=0.0, edge_type=None)
  cad.find_edges_on_face(face, edge_type=None)
  cad.find_planar_faces(target=None, normal=None, z=None, x=None, y=None)
  cad.find_cylindrical_faces(target=None, radius=None, cx=None, cy=None)
  cad.find_top_faces(target=None) / cad.find_bottom_faces(target=None) / cad.find_side_faces(target=None, side="+X")
"""
