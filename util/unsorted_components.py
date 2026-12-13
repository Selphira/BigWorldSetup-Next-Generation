"""Report the components of a game's mods that its default installation order does not place yet.

A component is expected in the order of a game when it declares the game id
(its own games, otherwise those of its mod) and one sequence of the game allows
it. It is placed when one sequence order lists it. Every option of a choice
(muc) is expected on its own. Mods installable in French are highlighted, and
the names are the French ones, falling back to English, then to the TRA label.

Order entries that match no expected component are reported as orphans.
Run from the project root:

    python -m util.unsorted_components --game eet [--output FILE]

The HTML report is written to var/dev/unsorted-components-<game>.html.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
import html
import json
import logging
from pathlib import Path
from typing import Any

from constants import (
    BASE_CATALOGUE_DIR,
    CATALOGUE_GAMES_DIR_NAME,
    CATALOGUE_MODS_DIR_NAME,
    CUSTOM_MODS_DIR,
    DEV_DIR,
)
from core.GameManager import GameManager
from core.GameModels import GameDefinition, GameSequence
from core.ModManager import select_mod_files

# util.unsorted_components: report of one game, "<prefix><game id>.html" in DEV_DIR
UNSORTED_COMPONENTS_REPORT_PREFIX = "unsorted-components-"


logger = logging.getLogger(__name__)

FRENCH = "fr_FR"
ENGLISH = "en_US"
# Language key of the mods without text, installable in any game language
ANY_LANGUAGE = "all"
MUC_TYPE = "muc"


# ---------------------------------------------------------------- catalogue


@dataclass(frozen=True, slots=True)
class CatalogueComponent:
    """Component as the order references it; a muc option is a component of its own."""

    key: str
    name: str
    choice_name: str
    games: tuple[str, ...]
    french: bool

    def supports_game(self, game_id: str) -> bool:
        return game_id in self.games


@dataclass(frozen=True, slots=True)
class CatalogueMod:
    """Mod definition reduced to what the order coverage needs."""

    id: str
    name: str
    custom: bool
    french: bool
    components: dict[str, CatalogueComponent]

    @classmethod
    def from_file(cls, path: Path, custom: bool) -> CatalogueMod:
        definition = json.loads(path.read_text(encoding="utf-8"))
        languages = definition.get("languages", {})
        texts = ComponentTexts(definition.get("translations", {}))

        components = {
            component.key: component
            for component in cls._read_components(
                definition.get("components", {}),
                tuple(definition.get("games", [])),
                languages,
                texts,
            )
        }

        return cls(
            id=path.stem.lower(),
            name=definition.get("name", path.stem),
            custom=custom,
            french=is_french(languages),
            components=components,
        )

    @staticmethod
    def _read_components(
        raw_components: dict[str, Any],
        mod_games: tuple[str, ...],
        mod_languages: Any,
        texts: ComponentTexts,
    ) -> Iterator[CatalogueComponent]:
        for key, raw in raw_components.items():
            games = tuple(raw.get("games") or mod_games)
            french = is_french(raw.get("languages") or mod_languages)

            if raw.get("type") != MUC_TYPE:
                name = texts.name(key, raw.get("label", ""))
                yield CatalogueComponent(key.lower(), name, "", games, french)
                continue

            choice_name = texts.name(key, "")
            labels = raw.get("labels", {})
            for option in raw.get("components", []):
                name = texts.name(option, labels.get(option, ""))
                yield CatalogueComponent(option.lower(), name, choice_name, games, french)


class ComponentTexts:
    """Component names of a mod: French first, then English, then the TRA label."""

    def __init__(self, translations: dict[str, Any]) -> None:
        self._names_by_priority: list[dict[str, str]] = [
            translations.get(language, {}).get("components", {})
            for language in (FRENCH, ENGLISH)
        ]

    def name(self, key: str, label: str) -> str:
        for names in self._names_by_priority:
            if names.get(key):
                return names[key]

        return label


def is_french(languages: Any) -> bool:
    """Whether the languages (dict of WeiDU indexes or list of codes) allow a French install."""
    return FRENCH in languages or ANY_LANGUAGE in languages


def load_mods(mods_dir: Path, custom_mods_dir: Path) -> dict[str, CatalogueMod]:
    """Load the mods the application would load, custom definitions included."""
    mods = {}
    for path, custom in select_mod_files(mods_dir, custom_mods_dir):
        mod = CatalogueMod.from_file(path, custom)
        mods[mod.id] = mod

    return mods


# ---------------------------------------------------------------- coverage


class OrphanReason(StrEnum):
    """Why an order entry matches no expected component."""

    UNKNOWN_MOD = "Mod inconnu"
    UNKNOWN_COMPONENT = "Composant inconnu du mod"
    INCOMPATIBLE_GAME = "Composant non compatible avec le jeu"
    BLOCKED = "Mod ou composant exclu de la séquence"


@dataclass(frozen=True, slots=True)
class OrphanEntry:
    sequence_game: str
    position: int
    reference: str
    reason: OrphanReason


@dataclass(frozen=True, slots=True)
class UnsortedMod:
    mod: CatalogueMod
    components: tuple[CatalogueComponent, ...]
    expected_count: int


@dataclass(frozen=True, slots=True)
class CoverageReport:
    game: GameDefinition
    unsorted_mods: tuple[UnsortedMod, ...]
    orphans: tuple[OrphanEntry, ...]
    expected_count: int
    unsorted_count: int


class OrderCoverage:
    """Compare the expected components of a game with the orders of its sequences."""

    def __init__(self, game: GameDefinition, mods: dict[str, CatalogueMod]) -> None:
        self._game = game
        self._mods = mods

    def build_report(self) -> CoverageReport:
        placed = {
            reference for sequence in self._game.sequences for reference in sequence.order
        }

        unsorted_mods = []
        expected_count = 0
        for mod in sorted(self._mods.values(), key=lambda mod: mod.name.lower()):
            expected = [c for c in mod.components.values() if self._is_expected(mod, c)]
            missing = tuple(c for c in expected if f"{mod.id}:{c.key}" not in placed)

            expected_count += len(expected)
            if missing:
                unsorted_mods.append(UnsortedMod(mod, missing, len(expected)))

        return CoverageReport(
            game=self._game,
            unsorted_mods=tuple(unsorted_mods),
            orphans=tuple(self._find_orphans()),
            expected_count=expected_count,
            unsorted_count=sum(len(unsorted.components) for unsorted in unsorted_mods),
        )

    def _is_expected(self, mod: CatalogueMod, component: CatalogueComponent) -> bool:
        return component.supports_game(self._game.id) and any(
            self._is_allowed(sequence, mod, component) for sequence in self._game.sequences
        )

    @staticmethod
    def _is_allowed(
        sequence: GameSequence, mod: CatalogueMod, component: CatalogueComponent
    ) -> bool:
        return sequence.is_mod_allowed(mod.id) and sequence.is_component_allowed(
            mod.id, component.key
        )

    def _find_orphans(self) -> Iterator[OrphanEntry]:
        for sequence in self._game.sequences:
            for position, reference in enumerate(sequence.order, start=1):
                reason = self._orphan_reason(sequence, reference)
                if reason:
                    yield OrphanEntry(sequence.game, position, reference, reason)

    def _orphan_reason(self, sequence: GameSequence, reference: str) -> OrphanReason | None:
        mod_id, _, key = reference.partition(":")
        mod = self._mods.get(mod_id)
        if mod is None:
            return OrphanReason.UNKNOWN_MOD

        component = mod.components.get(key)
        if component is None:
            return OrphanReason.UNKNOWN_COMPONENT
        if not component.supports_game(self._game.id):
            return OrphanReason.INCOMPATIBLE_GAME
        if not self._is_allowed(sequence, mod, component):
            return OrphanReason.BLOCKED

        return None


# ---------------------------------------------------------------- HTML report


class HtmlReportWriter:
    """Self-contained HTML page of a coverage report, filterable in the browser."""

    def write(self, report: CoverageReport, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render(report), encoding="utf-8")

    def render(self, report: CoverageReport) -> str:
        french_mods = [u for u in report.unsorted_mods if u.mod.french]
        summary = (
            f"{report.unsorted_count} composants non triés sur {report.expected_count} "
            f"attendus, dans {len(report.unsorted_mods)} mods "
            f"(dont {len(french_mods)} installables en français, "
            f"{sum(len(u.components) for u in french_mods)} composants) ; "
            f"{len(report.orphans)} entrées orphelines dans l'ordre."
        )
        mods_html = "\n".join(self._render_mod(unsorted) for unsorted in report.unsorted_mods)

        return PAGE_TEMPLATE.format(
            title=html.escape(f"Composants non triés : {report.game.name}"),
            summary=html.escape(summary),
            mods=mods_html or "<p>Tous les composants attendus sont dans l'ordre.</p>",
            orphans=self._render_orphans(report.orphans),
        )

    @staticmethod
    def _render_mod(unsorted: UnsortedMod) -> str:
        mod = unsorted.mod
        badges = '<span class="badge fr">FR</span>' if mod.french else ""
        if mod.custom:
            badges += '<span class="badge">personnalisé</span>'

        rows = "\n".join(
            f'<tr class="{"fr" if c.french else "other"}">'
            f"<td><code>{html.escape(mod.id)}:{html.escape(c.key)}</code></td>"
            f"<td>{html.escape(c.choice_name)}</td>"
            f"<td>{html.escape(c.name) or '<em>sans nom</em>'}</td>"
            f"<td>{'FR' if c.french else ''}</td></tr>"
            for c in unsorted.components
        )

        return (
            f'<details class="mod {"fr" if mod.french else "other"}" open '
            f'data-search="{html.escape(f"{mod.name} {mod.id}".lower())}">'
            f"<summary>{badges}<strong>{html.escape(mod.name)}</strong> "
            f"<code>{html.escape(mod.id)}</code> "
            f'<span class="count">{len(unsorted.components)} / {unsorted.expected_count}'
            f"</span></summary>"
            "<table><thead><tr><th>Référence</th><th>Choix</th><th>Composant</th>"
            f"<th>Langue</th></tr></thead><tbody>{rows}</tbody></table></details>"
        )

    @staticmethod
    def _render_orphans(orphans: tuple[OrphanEntry, ...]) -> str:
        if not orphans:
            return "<p>Aucune entrée orpheline.</p>"

        rows = "\n".join(
            f"<tr><td>{html.escape(o.sequence_game)}</td><td>{o.position}</td>"
            f"<td><code>{html.escape(o.reference)}</code></td>"
            f"<td>{html.escape(o.reason)}</td></tr>"
            for o in orphans
        )
        return (
            "<table><thead><tr><th>Séquence</th><th>Position</th><th>Référence</th>"
            f"<th>Raison</th></tr></thead><tbody>{rows}</tbody></table>"
        )


PAGE_TEMPLATE = """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{ color-scheme: light dark; --accent: #2563eb; --muted: #6b7280;
  --fr-bg: rgba(37, 99, 235, .10); --line: rgba(127, 127, 127, .25); }}
body {{ font: 14px/1.45 system-ui, sans-serif; max-width: 1100px; margin: 2rem auto;
  padding: 0 1rem; }}
h1 {{ font-size: 1.5rem; margin-bottom: .25rem; }}
.summary {{ color: var(--muted); margin-top: 0; }}
.toolbar {{ display: flex; gap: 1.25rem; align-items: center; flex-wrap: wrap;
  position: sticky; top: 0; padding: .75rem 0; background: Canvas;
  border-bottom: 1px solid var(--line); z-index: 1; }}
.toolbar input[type=search] {{ flex: 1; min-width: 14rem; padding: .4rem .6rem; }}
details.mod {{ border: 1px solid var(--line); border-radius: 6px; margin: .6rem 0;
  padding: .2rem .8rem; }}
details.mod.fr {{ border: 2px solid var(--accent); background: var(--fr-bg); }}
details.mod.other {{ opacity: .8; }}
summary {{ cursor: pointer; padding: .4rem 0; }}
.count {{ float: right; color: var(--muted); }}
.badge {{ display: inline-block; font-size: .75rem; padding: 0 .4rem; margin-right: .4rem;
  border-radius: 4px; border: 1px solid var(--line); }}
.badge.fr {{ background: var(--accent); color: white; border-color: var(--accent);
  font-weight: bold; }}
table {{ width: 100%; border-collapse: collapse; margin: .3rem 0 .6rem; }}
th, td {{ text-align: left; padding: .25rem .5rem; border-top: 1px solid var(--line);
  vertical-align: top; }}
th {{ font-weight: 600; color: var(--muted); }}
tr.fr td:last-child {{ color: var(--accent); font-weight: bold; }}
code {{ font-size: .85em; }}
.hidden {{ display: none; }}
</style>
</head>
<body>
<h1>{title}</h1>
<p class="summary">{summary}</p>
<div class="toolbar">
  <input type="search" id="filter" placeholder="Filtrer par nom ou identifiant de mod">
  <label><input type="checkbox" id="french-only"> Mods en français uniquement</label>
  <button type="button" id="toggle">Tout replier</button>
</div>
<h2>Composants absents de l'ordre</h2>
<div id="mods">
{mods}
</div>
<h2>Entrées orphelines de l'ordre</h2>
{orphans}
<script>
const filter = document.getElementById("filter");
const frenchOnly = document.getElementById("french-only");
const mods = [...document.querySelectorAll("details.mod")];
function apply() {{
  const text = filter.value.trim().toLowerCase();
  for (const mod of mods) {{
    const hidden = (frenchOnly.checked && !mod.classList.contains("fr"))
      || (text && !mod.dataset.search.includes(text));
    mod.classList.toggle("hidden", hidden);
  }}
}}
filter.addEventListener("input", apply);
frenchOnly.addEventListener("change", apply);
document.getElementById("toggle").addEventListener("click", (event) => {{
  const open = mods.some((mod) => mod.open);
  mods.forEach((mod) => {{ mod.open = !open; }});
  event.target.textContent = open ? "Tout déplier" : "Tout replier";
}});
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- entry point


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    games_manager = GameManager(BASE_CATALOGUE_DIR / CATALOGUE_GAMES_DIR_NAME)
    games_manager.load_games()

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--game", required=True, choices=sorted(games_manager.games))
    parser.add_argument("--output", type=Path, help="HTML report path")
    args = parser.parse_args()

    game = games_manager.get(args.game)
    mods = load_mods(BASE_CATALOGUE_DIR / CATALOGUE_MODS_DIR_NAME, CUSTOM_MODS_DIR)
    report = OrderCoverage(game, mods).build_report()

    output_path = args.output or DEV_DIR / f"{UNSORTED_COMPONENTS_REPORT_PREFIX}{game.id}.html"
    HtmlReportWriter().write(report, output_path)

    print(
        f"{report.unsorted_count}/{report.expected_count} components not in the order "
        f"({len(report.unsorted_mods)} mods), {len(report.orphans)} orphan entries: "
        f"{output_path}"
    )


if __name__ == "__main__":
    main()
