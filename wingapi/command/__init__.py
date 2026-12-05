"""grandMA2-style command line for the WING: ``Engine(client).execute("ch 1 thru 8 fader at -10")``."""
from .engine import Engine, Workspace, parse_value
from .syntax import CommandError, parse

__all__ = ["Engine", "Workspace", "CommandError", "parse", "parse_value"]
