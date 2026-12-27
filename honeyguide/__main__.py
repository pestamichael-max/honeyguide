"""Allow ``python -m honeyguide``; delegates wholly to ``cli.main``."""

import sys

from .cli import main

sys.exit(main())
