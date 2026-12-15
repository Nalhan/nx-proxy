"""Revolved stepped hub/pulley with bolt circle and central bore.

Run: python -m nx_proxy run --rollback-on-error examples/cad_pulley.py
"""

from nx_proxy import cad


def main():
    part = cad.new_part("cad_pulley", units="mm")

    # Revolve a closed (r, z) cross-section on XZ plane around the Z axis
    profile = [
        (10, 0),
        (45, 0),
        (45, 8),
        (38, 12),
        (38, 22),
        (45, 26),
        (45, 34),
        (22, 34),
        (22, 48),
        (10, 48),
    ]
    body = cad.revolve_profile(profile, axis_origin=(0, 0, 0), axis_dir=(0, 0, 1), name="HUB")

    # 6x M6 bolt circle on the flat flange face
    pts = cad.bolt_circle_points(count=6, pcd=62, z=34)
    cad.simple_holes(points=pts, diameter=6.5, start_chamfer=0.5, target=body)

    # Chamfer outer top/bottom bore rims
    cad.chamfer_edges(cad.find_circular_edges(body, z=48, radius=22), offset=1.5)
    cad.chamfer_edges(cad.find_circular_edges(body, z=0, radius=45), offset=1.5)

    cad.finish_view()
    return {
        "part": part.Leaf,
        "bbox": cad.bounding_box(body),
        "features": len(list(part.Features)),
    }


if __name__ == "__main__":
    main()
