import sys
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("Mutua requires Python 3.11 or later")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from mutua.__main__ import main

main()
