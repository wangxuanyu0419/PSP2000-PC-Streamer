"""python -m pc_streamer: the same as running main.py."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import main

if __name__ == "__main__":
    main.cli()
