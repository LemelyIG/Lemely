"""The session's patched environment reaches the cached ``Settings`` (not just new instances).

``tests/conftest.py`` turns usage and teacher-seat enforcement off by patching the environment
once per session. ``get_settings()`` is an ``lru_cache``, and a module that calls ``create_app()``
while pytest is still importing test files fills it before that patch exists. Importing
``test_authz_matrix_complete`` below does exactly that at collection, so this file fails on its
own, in any order, if the conftest fixtures ever stop dropping the stale cache.
"""

from __future__ import annotations

from lemely.web.deps import get_settings
from tests import test_authz_matrix_complete  # noqa: F401  (import fills the settings cache)


def test_cached_settings_see_the_session_environment_patches() -> None:
    settings = get_settings()
    assert settings.usage.enforce is False
    assert settings.team.enforce_teacher_seats is False
