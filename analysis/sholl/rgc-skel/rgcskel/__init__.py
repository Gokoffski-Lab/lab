"""rgc-skel: automated RGC dendrite skeletons from confocal stacks.

foreground mask -> kimimaro (TEASAR) skeleton -> soma nodes from Cellpose 3D ->
E-Cut soma assignment -> navis cleanup, Sholl and morphometry.
"""
from .config import load_config
from .pipeline import run_field

__all__ = ["load_config", "run_field"]
__version__ = "0.1.0"
