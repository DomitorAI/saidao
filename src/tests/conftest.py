# SPDX-License-Identifier: GPL-3.0-or-later
"""Lets `python -m pytest src/tests` work from the top of the repository too."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
