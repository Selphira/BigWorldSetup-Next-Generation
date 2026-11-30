"""Identity of a component reference: equality, hash and what is persisted of it."""

import copy
from dataclasses import FrozenInstanceError, asdict
import json
import pickle

import pytest

from core.ComponentReference import ComponentReference
from core.InstallationJournal import Operation
from core.Rules import DependencyRule


def test_references_differing_by_the_case_of_their_mod_are_one_key() -> None:
    upper, lower = ComponentReference("MyMod", "1"), ComponentReference("mymod", "1")

    assert upper == lower
    assert {upper: "kept"}[lower] == "kept"
    assert hash(lower) == hash(("mymod", "1"))


def test_persisted_requirement_holds_only_the_mod_and_the_key() -> None:
    rule = DependencyRule.from_dict({"source": "a:0", "target": "b:1"})

    key = Operation.requirement_key(
        json.loads(json.dumps(asdict(rule), default=lambda value: value.value))
    )

    assert json.loads(key)["targets"] == [{"mod_id": "b", "comp_key": "1"}]


def test_copied_and_unpickled_references_stay_equal_and_hashable() -> None:
    reference = ComponentReference("mod", "0.1.2")

    for duplicate in (
        copy.copy(reference),
        copy.deepcopy(reference),
        pickle.loads(pickle.dumps(reference)),
    ):
        assert duplicate == reference
        assert duplicate in {reference}


def test_reference_cannot_be_changed() -> None:
    reference = ComponentReference("mod", "0")

    with pytest.raises(FrozenInstanceError):
        reference.comp_key = "1"  # type: ignore[misc]
