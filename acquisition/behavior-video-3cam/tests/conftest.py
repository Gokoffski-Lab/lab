"""Forces offscreen Qt rendering so GUI tests run with zero display attached
-- matches "the whole app must run with zero hardware attached" in spirit:
no display server should be required to prove the widgets behave correctly.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# pylon's camera emulator: three software cameras (0815-0000..0002), so the
# Basler tests can stream a full 3-camera rig with no hardware. Must be set
# before pylon's transport layer factory first initializes.
os.environ.setdefault("PYLON_CAMEMU", "3")

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
