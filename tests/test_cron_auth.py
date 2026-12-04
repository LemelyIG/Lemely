from __future__ import annotations

import pytest
from fastapi import HTTPException
from pydantic import SecretStr

from lemely.web.cron_auth import require_cron_secret


def test_unset_secret_hides_the_route() -> None:
    with pytest.raises(HTTPException) as exc:
        require_cron_secret(None, "anything")
    assert exc.value.status_code == 404


@pytest.mark.parametrize("presented", [None, "", "wrong"])
def test_missing_or_wrong_secret_is_forbidden(presented: str | None) -> None:
    with pytest.raises(HTTPException) as exc:
        require_cron_secret(SecretStr("right"), presented)
    assert exc.value.status_code == 403


def test_empty_configured_secret_never_matches() -> None:
    with pytest.raises(HTTPException) as exc:
        require_cron_secret(SecretStr(""), "")
    assert exc.value.status_code == 403


def test_matching_secret_passes() -> None:
    require_cron_secret(SecretStr("right"), "right")
