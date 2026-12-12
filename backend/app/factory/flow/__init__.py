"""The new nine-step factory flow (SPEC_FACTORY_NEW_FLOW_LOCKED_11DEC).

This package holds the factory flow as the locked spec defines it: the build
levels and their data (``levels``, ``standards/build_levels.json``), the
chat that ends in the chat brief (``chat``, ``chat_session``,
``chat_brief``), the architect order contract (``architect_order``) and the
Architect's level-aware draft (``architect_draft``). Each later step of the flow lands
here when it is really built.

The flow stands on its own: no module in this package imports
``app.factory.build`` or anything under it, directly or through another
module. ``tests/factory/flow/test_flow_imports.py`` enforces that.
"""
