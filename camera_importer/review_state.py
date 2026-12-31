"""GTK-free selection and position logic for the photo review window.

Extracted so the behaviour that repeatedly regressed (checkbox ticking,
Keep-photo position retention) is covered by unit tests instead of manual probing.
"""
from dataclasses import dataclass, field


@dataclass
class ReviewState:
    """Tracks which photos are ticked and where the user is reviewing."""
    ticked: set = field(default_factory=set)

    def toggle(self, key):
        if key in self.ticked:
            self.ticked.discard(key)
        else:
            self.ticked.add(key)

    def set_visible(self, visible_keys, all_keys):
        """Tick-all/untick-all: if every visible row is already ticked, untick them."""
        if visible_keys and visible_keys <= self.ticked:
            self.ticked -= visible_keys
        else:
            self.ticked |= visible_keys

    def anchor_keys(self, selected_key):
        """Keys to act on: ticked rows win, else the selected photo."""
        return set(self.ticked) or ({selected_key} if selected_key else set())

    def clear(self):
        self.ticked.clear()


def next_visible_key(keys, key):
    """Position to select after the row `key` leaves the current filter.

    Keeps the user at the same list position: since the acted-on row is removed,
    the row that shifts into its slot is the one after it in the original order.
    Returns None when the acted-on row was last, so the caller can fall back to
    the first row of the (possibly shorter) list.
    """
    if key not in keys:
        return keys[0] if keys else None
    index = keys.index(key)
    return keys[index + 1] if index + 1 < len(keys) else None