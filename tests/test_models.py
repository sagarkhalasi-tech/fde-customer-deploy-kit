import pytest

from fde_kit.models import ENTITIES, FieldSpec, KitError, get_entity


def test_known_entities():
    assert set(ENTITIES) == {"customer", "ticket"}


def test_entity_helpers():
    customer = get_entity("customer")
    assert customer.key == "customer_id"
    assert "email" in customer.field_names()
    assert "customer_id" in customer.required_names()
    assert customer.get("status").choices == ("active", "inactive", "churned")
    assert customer.get("nope") is None


def test_unknown_entity_message_lists_options():
    with pytest.raises(KitError, match="Known entities: customer, ticket"):
        get_entity("invoice")


def test_field_spec_validates_type_and_choices():
    with pytest.raises(ValueError):
        FieldSpec("x", "banana")
    with pytest.raises(ValueError):
        FieldSpec("x", "enum")
