"""Read a local search-result thumbnail without contacting the AI service."""
import argparse
import base64
import json
from pathlib import Path
import sys

from validate import SUFFIXES, extract_frame


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("seconds", type=float)
    args = parser.parse_args()
    if args.path.suffix.lower() not in SUFFIXES or not args.path.is_file():
        parser.error("原视频不可用。")
    image, _ = extract_frame(args.path, args.seconds)
    print(json.dumps({"jpeg": base64.b64encode(image).decode("ascii")}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
