"""Only new names must fit a single URL path segment."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from api_gateway.management.configuration import (
    ProviderCredentialCreate,
    ProviderCredentialResponse,
)
from api_gateway.schemas.auth import RoleCreate, RoleResponse


@pytest.mark.parametrize("name", ["", "  ", ".", " .. ", "...", "a/b", r"a\b", "a\x00b", "a\nb"])
def test_new_role_and_credential_names_must_be_addressable(name):
    with pytest.raises(ValidationError):
        RoleCreate(name=name)
    with pytest.raises(ValidationError):
        ProviderCredentialCreate(name=name, credential_type="token", value="sample")


def test_names_are_trimmed_without_restricting_punctuation_or_unicode():
    name = " Déploiement 50%? #2 "
    assert RoleCreate(name=name).name == name.strip()
    assert ProviderCredentialCreate(name=name, credential_type="token", value="sample").name == name.strip()


def test_old_names_can_still_be_listed():
    now = datetime.now(timezone.utc)
    role = RoleResponse(name="old/role", created_at=now, updated_at=now, permissions=[])
    credential = ProviderCredentialResponse(
        name="old/token", provider="huggingface", credential_type="token", is_active=True,
    )
    assert role.name == "old/role"
    assert credential.name == "old/token"
