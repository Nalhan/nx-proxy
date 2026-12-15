"""Example NXOpen script executed via `python -m nx_proxy run examples/create_block.py`.

Creates a new millimeter part (if none is open) and builds a 100x50x25 mm block,
then prints the created body's tag and journal identifier.
"""

import NXOpen


def main():
    session = NXOpen.Session.GetSession()
    work_part = session.Parts.Work
    if work_part is None:
        raise RuntimeError("No active work part is open in NX. Open or create a part first.")

    block_builder = work_part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
    try:
        block_builder.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        block_builder.SetOriginAndLengths(
            NXOpen.Point3d(0.0, 0.0, 0.0),
            "100",
            "50",
            "25",
        )
        block_builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        feature = block_builder.Commit()
    finally:
        block_builder.Destroy()

    print("Created block feature:", feature.JournalIdentifier, "tag=", feature.Tag)
    return {
        "feature_tag": feature.Tag,
        "journal_id": feature.JournalIdentifier,
        "body_count": len(list(work_part.Bodies)),
    }


if __name__ == "__main__":
    main()
