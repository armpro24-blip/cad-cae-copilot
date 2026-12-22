"""Replay the frozen 3 mm run: python replay.py part.aieng audit-directory."""
import hashlib
import json
from pathlib import Path
import sys
import zipfile

from aieng.simulation.scoped_measurements import SolvedProject
from fixture_distance import support_distance


def replay(package: Path, audit: Path):
    """Use packaged DISP and the independently printed audit fields (project DAT is empty)."""
    with zipfile.ZipFile(package) as z:
        project = SolvedProject(z, "run_001", frame="global")
        u = project.face_displacement("load_001", "Uz", unit="mm")
        printed = (audit / "audit.inp").read_text(encoding="ascii")
        dat = (audit / "audit.dat").read_bytes()
        if not (
            u["element_count"] == 56549
            and u["face_ids"] == ["face_017"]
            and u["deck_sha256"] == "b6ea18a550890fa1a9f0f3384cbcfd218b470990057279e446926e5da7e2d743"
            and hashlib.sha256(z.read(u["source"])).hexdigest()
            == "6a2f4027043c4f81874647b4731a4e22b3e426a5624fa72f89b3813d71dc374e"
            and printed.replace("*EL PRINT,ELSET=EALL\nS,COORD\n", "", 1)
            == z.read(u["deck"]).decode().replace("\r\n", "\n")
            and "*EL PRINT,ELSET=EALL\nS,COORD\n" in printed
            and hashlib.sha256(dat).hexdigest()
            == "32b11934575b54cd214cbc7f4f3b229ae1c18c233a91d7816df29c27328bee0c"
        ):
            raise ValueError("not the frozen run and print-only audit")
        stress = project._stress(
            dat, "audit/audit.dat", {"face_021", "face_033"}, support_distance, 5, "MPa"
        )
        # E12.5 nodal output; E13.6 printed stresses, reference rounded to 0.01 MPa.
        if not (
            abs(u["bernstein_upper_bound"] - 0.03327505) <= 2e-7
            and u["bernstein_upper_bound"] < 0.03328
            and abs(stress["sampled_max"] - 38.49) <= 0.005
        ):
            raise ValueError("frozen reference mismatch")
        return {"displacement": u, "stress": stress}


if __name__ == "__main__":
    print(json.dumps(replay(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))
