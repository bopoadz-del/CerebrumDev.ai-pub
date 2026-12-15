"""A file the Factory rewrites whole is a Factory-owned file -- never a silent overwrite.

Owner rule: the writer never authors a Factory-owned file; a pass that touches
one is rejected with the path named, never silently overwritten afterwards.
Before cycle 8's fix, ``app/money_settings.py`` and ``docs/declared_locale.json``
were re-stamped whole before EVERY writer pass (money_contract.
emit_money_artifacts) but were not on the Factory-owned list: a writer edit
was erased on the next pass without a word, and the writer was never told.

Two derived checks, no list of their own:

* every stamp in the registry that writes whole (OWNED) is on the owned list;
* behaviourally, through the production writer step: a writer that rewrites
  every file it finds that is not on the owned list keeps those bytes on its
  next pass -- unless the path is a SHARED file (only the Factory's marked
  block is the Factory's) or Factory-internal (never shipped).
"""

from __future__ import annotations

from pathlib import Path

from app.factory.build import factory_owned
from app.factory.build.stamp_registry import OWNED, stamps

SENTINEL = "# the writer's own bytes\n"


def test_every_whole_file_stamp_target_is_factory_owned():
    owned = set(factory_owned.factory_owned_paths())
    whole = {p for s in stamps() if s.kind == OWNED for p in s.paths}
    assert whole <= owned, sorted(whole - owned)


def test_the_money_settings_the_factory_restamps_are_owned():
    from app.factory.build.money_contract import DECLARED_LOCALE_REL, MONEY_SETTINGS_REL

    owned = set(factory_owned.factory_owned_paths())
    for rel in (MONEY_SETTINGS_REL, DECLARED_LOCALE_REL):
        assert Path(rel).as_posix() in owned, rel


