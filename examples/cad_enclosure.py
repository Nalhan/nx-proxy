"""Hollow electronics enclosure with shell, mounting ears, and ventilation slots.

Run: python -m nx_proxy run --rollback-on-error examples/cad_enclosure.py
"""

from nx_proxy import cad


def main():
    part = cad.new_part("cad_enclosure", units="mm")

    # Main box 120 x 80 x 40 mm with R=8 mm outer vertical corners
    body = cad.extrude_rect(width=120, height=80, depth=40, centered=True, name="BOX")
    cad.fillet_edges(cad.find_vertical_edges(body, x_abs=60, y_abs=40), radius=8)

    # Hollow out with 3 mm walls, opening the top face
    cad.shell_body(thickness=3.0, open_faces=cad.find_top_faces(body), target=body)

    # Add two side mounting tabs at Z=0..6 mm with M5 countersunk holes
    cad.extrude_rect(width=150, height=30, depth=6, z=0, centered=True, boolean="unite", target=body, name="TABS")
    cad.countersink_holes(
        points=[(-68, 0, 6), (68, 0, 6)],
        hole_diameter=5.5,
        csink_diameter=10.5,
        csink_angle=90,
        target=body,
    )

    # Cut 3 bottom ventilation slots through the 3 mm floor
    for y_off in (-16, 0, 16):
        cad.extrude_slot(
            length=60, width=6, depth=10, cx=0, cy=y_off, z=-2,
            boolean="subtract", target=body,
        )

    cad.finish_view()
    return {
        "part": part.Leaf,
        "bbox": cad.bounding_box(body),
        "features": len(list(part.Features)),
    }


if __name__ == "__main__":
    main()
