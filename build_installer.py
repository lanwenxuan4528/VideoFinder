from pathlib import Path
import shutil
import struct
import sys

launcher, payload, output = map(Path, sys.argv[1:])
with output.open("wb") as target:
    for path in (launcher, payload):
        with path.open("rb") as source:
            shutil.copyfileobj(source, target)
    target.write(struct.pack("<qQ", payload.stat().st_size, 0x5646494E44455232))
