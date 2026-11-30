"""Console streams that can carry any track or artist name."""

import sys
from typing import TextIO


def utf8_streams(*streams: TextIO) -> None:
    """Switch the given streams (stdout and stderr by default) to UTF-8, replacing what can't be written.

    On Windows a piped stream uses the ANSI code page (cp1252), so printing a name such as "Michał" raised
    UnicodeEncodeError mid-request: the worker answered the whole request as invalid and a CLI command
    failed. Streams that can't be reconfigured (test buffers) are left alone.

    Args:
        *streams (TextIO): The streams to switch; stdout and stderr when none are given.
    """
    for stream in streams or (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                continue
