import os
from pathlib import Path
Path(os.environ["SDLC_PUBLICATION_CANARY_PATH"]).write_text("candidate executed")

# Publication proof uses the ref, not the eventually consistent PR cache.
