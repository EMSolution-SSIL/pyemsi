"""Progress of the long checks (Validate, the job before a mesh run). GUI-free: the checks call step(), detail() and
tick(); a listener the GUI sets shows them and may stop the work by raising Cancelled from inside a call."""

import time
from contextlib import contextmanager

_listener = None  # listener(text, done, total, detail); None for what did not change. None when nobody listens
_last = 0.0  # time.monotonic() of the last call to the listener
TICK = 0.1  # seconds between the listener calls of detail() and tick()


class Cancelled(Exception):
    """The user stopped the work."""


def step(text, done=None, total=None):
    """The work moved on to text (its detail cleared); done of total steps when both are given."""
    global _last
    if _listener is not None:
        _last = time.monotonic()
        _listener(text, done, total, "")


def detail(text):
    """Where the current step is ("start face 3 of 40"); shown at most every TICK seconds."""
    global _last
    if _listener is not None and time.monotonic() - _last >= TICK:
        _last = time.monotonic()
        _listener(None, None, None, text)


def tick():
    """Still working: lets the listener redraw (and cancel) at most every TICK seconds."""
    global _last
    if _listener is not None and time.monotonic() - _last >= TICK:
        _last = time.monotonic()
        _listener(None, None, None, None)


@contextmanager
def listening(listener):
    """Call listener for the steps of the work done inside the with block."""
    global _listener
    before, _listener = _listener, listener
    try:
        yield
    finally:
        _listener = before
