"""Generic OSC 1.0 (Open Sound Control) over UDP. Nothing here is WING-specific."""
from .message import Arg, Bundle, Message, decode, encode, match
from .transport import OscEndpoint, open_client, open_server
