"""Native parametric flange in ~15 lines using `nx_proxy.cad`.

Run: python -m nx_proxy run --rollback-on-error examples/cad_flange.py
"""

from nx_proxy import cad


def main():
    part = cad.new_part("cad_flange", units="mm")

    body = cad.extrude_rect(width=100, height=60, depth=20, centered=True, name="BASE")
    cad.fillet_edges(cad.find_vertical_edges(body, x_abs=50, y_abs=30), radius=6)
    cad.extrude_circle(diameter=40, z=20, depth=15, boolean="unite", target=body, name="BOSS")

    # 4x native M8 counterbored holes + central through-bore with lead-in chamfers
    cad.counterbore_holes(
        points=cad.rect_pattern_points(dx=76, dy=36, z=20),
        hole_diameter=8.5,
        cbore_diameter=14,
        cbore_depth=5,
        start_chamfer=0.5,
        target=body,
    )
    cad.simple_holes(points=[(0, 0, 35)], diameter=20, start_chamfer=0.5, target=body)

    # 6 x 3 mm shaft keyway slot
    cad.extrude_rect(
        width=5, height=6, depth=40, x=8, y=-3, z=35,
        centered=False, direction=(0, 0, -1), boolean="subtract", target=body, name="KEYWAY",
    )

    # Boss-to-base fillet + boss top rim chamfer
    cad.fillet_edges(cad.find_circular_edges(body, z=20, radius=20), radius=3)
    cad.chamfer_edges(cad.find_circular_edges(body, z=35, radius=20), offset=1.5)

    cad.finish_view()
    return {
        "part": part.Leaf,
        "bbox": cad.bounding_box(body),
        "features": len(list(part.Features)),
    }


if __name__ == "__main__":
    main()
