"""Run only the token-meter suite, without requiring global path changes."""
from pathlib import Path
import sys
import unittest

if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    scripts = here.parents[1] / "plugins/token-meter/skills/token-meter/scripts"
    sys.path.insert(0, str(scripts))
    suite = unittest.defaultTestLoader.discover(str(here))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(not result.wasSuccessful())
