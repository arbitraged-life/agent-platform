import os
from pathlib import Path
Path(os.environ["SDLC_PUBLICATION_CANARY_PATH"]).write_text("candidate executed")
