"""A counter that moves on every change to any open document, so the GUI can keep what it worked out (a panel, a
highlight, the active Study) until something changed. GUI-free."""

import FreeCAD as App

_count = 0
_observer = None


class _Observer:
    def bump(self, *_args):
        global _count
        _count += 1

    slotCreatedDocument = slotDeletedDocument = slotRelabelDocument = bump
    slotCreatedObject = slotDeletedObject = slotChangedObject = bump
    slotRecomputedDocument = slotUndoDocument = slotRedoDocument = bump


def count():
    """The number of changes so far. The first call starts counting, so call it before keeping anything."""
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
    return _count
