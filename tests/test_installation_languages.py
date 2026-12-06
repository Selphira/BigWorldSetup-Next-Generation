"""Language given to WeiDU for each mod: the user's order, never no language at all."""

from pathlib import Path
from unittest.mock import Mock

from constants import INSTALLATION_TYPE_PAGE_ID, QUICK_MODE_OPTION
from tests.conftest import ModCatalogue, start_run, state_for


def options(quick_mode: bool, selected_languages: list[str]):
    """Page options of a run prepared in quick or custom mode."""
    values = {
        (INSTALLATION_TYPE_PAGE_ID, QUICK_MODE_OPTION): quick_mode,
        ("mod_selection", "selected_languages"): selected_languages,
    }
    return lambda page, option, default=None: values.get((page, option), default)


def french_then_english_state(
    tmp_path: Path, catalogue: ModCatalogue, rules, languages: dict[str, int]
) -> Mock:
    state = state_for(tmp_path, catalogue, rules, {0: ["a:0"]}, ["a:0"])
    state.get_languages_order.return_value = ["fr_FR", "en_US"]
    catalogue.get_mod_by_id("a").languages = languages
    return state


def test_quick_installation_offers_every_language_of_the_user_order(
    tmp_path: Path, catalogue: ModCatalogue, rules
) -> None:
    state = french_then_english_state(tmp_path, catalogue, rules, {"en_US": 0, "fr_FR": 2})
    # The selection page, never visited in quick mode, left no language selected
    state.get_page_option.side_effect = options(quick_mode=True, selected_languages=[])

    run = start_run(state)

    assert run.sequences[0].operations[0].language == 2


def test_custom_installation_keeps_the_languages_of_the_selection_page(
    tmp_path: Path, catalogue: ModCatalogue, rules
) -> None:
    state = french_then_english_state(tmp_path, catalogue, rules, {"en_US": 0, "fr_FR": 2})
    state.get_page_option.side_effect = options(quick_mode=False, selected_languages=["en_US"])

    run = start_run(state)

    assert run.sequences[0].operations[0].language == 0


def test_mod_without_any_offered_language_is_installed_in_its_first_one(
    tmp_path: Path, catalogue: ModCatalogue, rules
) -> None:
    state = french_then_english_state(tmp_path, catalogue, rules, {"de_DE": 1, "es_ES": 3})
    state.get_page_option.side_effect = options(quick_mode=True, selected_languages=[])

    run = start_run(state)

    assert run.sequences[0].operations[0].language == 1
