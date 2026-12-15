"""The Writer's targeted-test selection in the new engine (flow/writer_behaviour).

Two inputs per rule: a source path's reference tokens (a normal module, a
package __init__, and a path that strips to nothing), and the selection of the
tests that name a changed file against those that do not.
"""

from __future__ import annotations

import pytest

from app.factory.flow.writer_behaviour import _source_reference_tokens, select_targeted_tests


@pytest.mark.parametrize(
    "relpath,tokens",
    [
        ("app/actions/alpha.py", ["alpha", "app.actions.alpha"]),
        ("app/models.py", ["models", "app.models"]),
        # a package __init__ references the package, not "__init__"
        ("app/actions/__init__.py", ["actions", "app.actions"]),
        # a path that strips to nothing has no tokens
        ("__init__.py", []),
        # an empty stem yields no tokens (the `not stem` guard)
        (".py", []),
        # a bare __init__ (no .py) yields no tokens (the `stem == "__init__"` guard)
        ("pkg/__init__", []),
    ],
)
def test_source_reference_tokens(relpath, tokens):
    assert _source_reference_tokens(relpath) == tokens


@pytest.mark.parametrize(
    "changed,test_files,selected",
    [
        (
            ["app/actions/alpha.py"],
            [
                ("tests/test_a.py", "from app.actions import alpha\n"),
                ("tests/test_b.py", "import os\n"),
            ],
            ["tests/test_a.py"],
        ),
        # a test that names no changed file's token is not selected
        (
            ["app/actions/beta.py"],
            [("tests/test_a.py", "from app.actions import alpha\n")],
            [],
        ),
    ],
)
def test_select_targeted_tests(changed, test_files, selected):
    assert select_targeted_tests(changed, test_files) == selected
