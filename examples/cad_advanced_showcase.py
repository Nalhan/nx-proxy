"""Showcase of expanded `nx_proxy.cad` tools:
  - loft_sketches (square-to-round transition duct)
  - extrude_regular_polygon (hex nut pocket)
  - tube (3D swept hollow pipe / handle)
  - pattern_circular & pattern_linear
  - mirror_body & move_body
  - offset_faces
  - set_color & mass_properties
  - find_side_faces, find_cylindrical_faces, find_edges_on_face, find_horizontal_edges
"""

import os
import tempfile
from nx_proxy import cad


def main():
    part = cad.new_part("cad_showcase", units="mm")

    # 1. Lofted square-to-round nozzle (Z=0..40)
    sk_bot = cad.create_sketch(plane="XY", z=0, name="LOFT_BOT")
    cad.sketch_rect(sk_bot, width=60, height=60, centered=True, z=0)
    sk_top = cad.create_sketch(plane="XY", z=40, name="LOFT_TOP")
    cad.sketch_circle(sk_top, diameter=36, z=40)
    nozzle = cad.loft_sketches([sk_bot, sk_top], solid=True)

    # Offset top face upward by 5 mm and subtract a hex pocket
    top_faces = cad.find_top_faces(nozzle)
    cad.offset_faces(top_faces, distance=5.0)
    cad.extrude_regular_polygon(
        sides=6, flat_to_flat=20, depth=12, z=45,
        direction=(0, 0, -1), boolean="subtract", target=nozzle, name="HEX_POCKET",
    )
    cad.set_color(nozzle, "steel")

    # 2. Circular pattern of 4 small fins around the base, united into the nozzle
    fin = cad.extrude_rect(width=12, height=6, depth=15, x=34, y=0, z=0, centered=True, boolean="create")
    cad.pattern_circular(fin, count=4, axis_origin=(0, 0, 0), axis_dir=(0, 0, 1), unite_with=nozzle)
    cad.boolean_unite(nozzle, [fin])

    # 3. 3D swept hollow tube handle off to the side, then mirrored across YZ
    handle = cad.tube(
        path_points=[(55, 0, 10), (75, 0, 10), (75, 0, 35), (55, 0, 35)],
        outer_diameter=8.0,
        inner_diameter=4.0,
    )
    cad.set_color(handle, "brass")
    handle_mirror = cad.mirror_body(handle, plane="YZ", origin=(0, 0, 0), unite=False)
    cad.set_color(handle_mirror, "brass")

    # 4. Linear pattern of 3 standalone mounting standoffs + move_body copy
    standoff = cad.extrude_circle(diameter=10, depth=12, cx=-30, cy=-55, z=0, boolean="create")
    cad.set_color(standoff, "aluminum")
    copies = cad.pattern_linear(standoff, count_x=3, pitch_x=30, dir_x=(1, 0, 0))
    for c in copies:
        cad.set_color(c, "aluminum")

    moved_copy = cad.move_body(standoff, translate=(0, 110, 0), rotate_axis=(0, 0, 1), rotate_deg=45, copy=True)
    cad.set_color(moved_copy, "copper")

    # 5. Verify extra finders + mass properties + STL export
    side_x = cad.find_side_faces(nozzle, side="+X")
    cyl_faces = cad.find_cylindrical_faces(standoff, radius=5.0)
    top_edges = cad.find_edges_on_face(cad.find_top_faces(nozzle)[0])
    horiz_edges = cad.find_horizontal_edges(nozzle, z=0.0)
    mp = cad.mass_properties(nozzle, density_g_cm3=7.85)

    stl_path = os.path.join(tempfile.gettempdir(), "cad_showcase_test.stl")
    cad.export_stl(stl_path, target=nozzle)

    cad.finish_view()
    return {
        "part": part.Leaf,
        "body_count": len(cad.bodies()),
        "mass_props": mp,
        "side_x_faces": len(side_x),
        "cyl_faces": len(cyl_faces),
        "top_edges": len(top_edges),
        "horiz_z0_edges": len(horiz_edges),
        "stl_exists": os.path.isfile(stl_path) and os.path.getsize(stl_path) > 0,
    }


if __name__ == "__main__":
    main()
