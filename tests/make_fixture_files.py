"""Write the FICTIONAL fixture zips into a directory (used by the JavaScript tests)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixture_data as fx  # noqa: E402

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
(out / "MNB2027Q1NOV20.zip").write_bytes(fx.to_zip("MNB2027Q1NOV20", fx.boundary_rows()))
(out / "MNR2027Q1NOV20.zip").write_bytes(fx.to_zip("MNR2027Q1NOV20", fx.rate_rows()))
