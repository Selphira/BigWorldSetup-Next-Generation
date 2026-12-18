"""Language given to WeiDU for each mod: the user's order, never no language at all."""

from pathlib import Path
from unittest.mock import Mock

from core.InstallationConfig import InstallationConfig, QuickInstallOptions, SelectionOptions
from tests.conftest import ModCatalogue, start_run, state_for


def options(quick_mode: bool, selected_languages: list[str]) -> InstallationConfig:
    """Options of a run prepared in quick or custom mode."""
    return InstallationConfig(
        selection=SelectionOptions(selected_languages=selected_languages),
        quick_install=QuickInstallOptions(enabled=quick_mode),
    )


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
    state.config = options(quick_mode=True, selected_languages=[])

    run = start_run(state)

    assert run.sequences[0].operations[0].language == 2


def test_custom_installation_ignores_the_language_filter_of_the_selection_page(
    tmp_path: Path, catalogue: ModCatalogue, rules
) -> None:
    state = french_then_english_state(tmp_path, catalogue, rules, {"en_US": 0, "fr_FR": 2})
    state.config = options(quick_mode=False, selected_languages=["en_US"])

    run = start_run(state)

    assert run.sequences[0].operations[0].language == 2


def test_missing_first_language_falls_back_on_the_next_one_of_the_user_order(
    tmp_path: Path, catalogue: ModCatalogue, rules
) -> None:
    state = french_then_english_state(tmp_path, catalogue, rules, {"pl_PL": 0, "en_US": 1})
    # The user only shows French mods, but ranks English second
    state.config = options(quick_mode=False, selected_languages=["fr_FR"])

    run = start_run(state)

    assert run.sequences[0].operations[0].language == 1


def test_mod_without_any_offered_language_is_installed_in_its_first_one(
    tmp_path: Path, catalogue: ModCatalogue, rules
) -> None:
    state = french_then_english_state(tmp_path, catalogue, rules, {"de_DE": 1, "es_ES": 3})
    state.config = options(quick_mode=True, selected_languages=[])

    run = start_run(state)

    assert run.sequences[0].operations[0].language == 1
