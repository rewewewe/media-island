"""Include a Python distribution's adjacent SSL trust files when present."""
from pathlib import Path
import ssl

root = Path(ssl.__file__).parent
datas = [(str(p), ".") for p in root.glob("*-rejected-cas.pem") if p.is_file()]
