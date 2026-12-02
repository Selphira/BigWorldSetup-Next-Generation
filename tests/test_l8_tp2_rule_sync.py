"""TP2 rules use the completed component catalogue, including fallback definitions."""

import json
from pathlib import Path

import pytest

from constants import INI_RULE_ORIGIN, TP2_RULE_ORIGIN
from core.WeiDUTp2Parser import Tp2ParseError
from tests.conftest import RecordingSyncObserver
from util.mod_sync.models.sync_result import ModFilter, SyncConfig, SyncStatus
from util.mod_sync.orchestrator import ModSyncOrchestrator


def write_definition(root: Path, mod: str, components: dict, **fields: object) -> Path:
    path = root / "definitions" / f"{mod}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "tp2": mod,
                "games": ["bg2ee"],
                "components": components,
                **fields,
            }
        ),
        encoding="utf-8",
    )
    return path


def write_tp2(root: Path, mod: str, body: str) -> None:
    path = root / "extracts" / mod / f"{mod}.tp2"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"BACKUP ~{mod}/backup~\nAUTHOR ~Test~\nVERSION ~1~\n{body}", encoding="utf-8"
    )


def synchronizer(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    mods: tuple[str, ...],
    selected: frozenset[str] = frozenset(),
) -> ModSyncOrchestrator:
    config = SyncConfig(
        definitions_dir=root / "definitions",
        archives_dir=root / "archives",
        mods_dir=root / "extracts",
        # These mods have no source: they are created from LCC and their TP2 alone
        skip_new_without_files=False,
        mod_filter=ModFilter(tp2_names=selected),
        rule_report_file=root / "report.json",
    )
    orchestrator = ModSyncOrchestrator(config)
    monkeypatch.setattr(orchestrator.lcc_source, "fetch_all", lambda on_file=None: True)
    monkeypatch.setattr(
        orchestrator.lcc_source,
        "get_all_mods",
        lambda: {mod: {"tp2": mod, "games": ["bg2ee"]} for mod in mods},
    )
    return orchestrator


@pytest.mark.parametrize("mods", [("source", "target"), ("target", "source")])
@pytest.mark.parametrize("new_target", [False, True])
def test_rules_use_new_components_and_labels_regardless_of_mod_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mods: tuple[str, ...],
    new_target: bool,
) -> None:
    source_path = write_definition(tmp_path, "source", {"0": {"type": "std"}})
    if not new_target:
        write_definition(tmp_path, "target", {"9": {"type": "std", "label": "core"}})
    write_tp2(
        tmp_path,
        "source",
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_COMPONENT ~target.tp2~ ~9~ ~Old component~\n"
        "REQUIRE_PREDICATE MOD_IS_INSTALLED ~target.tp2~ "
        "(ID_OF_LABEL ~target.tp2~ ~core~) ~New core~\n",
    )
    write_tp2(tmp_path, "target", "BEGIN ~Core~ DESIGNATED 1 LABEL ~core~\n")
    orchestrator = synchronizer(tmp_path, monkeypatch, mods)

    stats = orchestrator.run()

    assert stats.errors == 0
    definition = json.loads(source_path.read_text(encoding="utf-8"))
    assert [rule["rule"] for rule in definition["rules"]["dependencies"]] == [
        "source(0):target(1)"
    ]
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert [(item["source"], item["target_component"], item["reason"]) for item in report] == [
        ("source:0", "9", "component_not_catalogued")
    ]
    assert (
        sum((stats.created, stats.updated, stats.unchanged, stats.skipped, stats.errors)) == 2
    )
    # A repeat run must not transiently remove and recreate the generated rules.
    stats = orchestrator.run()
    assert stats.unchanged == 2


@pytest.mark.parametrize("fallback", ["unselected", "unreadable", "save_failed"])
def test_rules_use_stored_target_components_when_the_target_cannot_be_updated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fallback: str,
) -> None:
    source_path = write_definition(tmp_path, "source", {"0": {"type": "std"}})
    target_path = write_definition(tmp_path, "target", {"9": {"type": "std"}})
    stored_target = target_path.read_bytes()
    write_tp2(
        tmp_path,
        "source",
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_COMPONENT ~target.tp2~ ~9~ ~Stored~\n"
        "REQUIRE_COMPONENT ~target.tp2~ ~1~ ~New~\n",
    )
    write_tp2(tmp_path, "target", "BEGIN ~New~ DESIGNATED 1\n")
    selected = frozenset({"source"}) if fallback == "unselected" else frozenset()
    orchestrator = synchronizer(tmp_path, monkeypatch, ("source", "target"), selected)
    if fallback == "unreadable":
        parse = orchestrator.tp2_source.parser.parse_file

        def fail_target(path: Path, *args: object) -> object:
            if path.stem == "target":
                raise Tp2ParseError("Unreadable target TP2")
            return parse(path, *args)

        monkeypatch.setattr(orchestrator.tp2_source.parser, "parse_file", fail_target)
    if fallback == "save_failed":
        save = orchestrator._save_definition

        def fail_target_save(path: Path, definition: dict) -> None:
            if path == target_path:
                raise OSError("Cannot save target")
            save(path, definition)

        monkeypatch.setattr(orchestrator, "_save_definition", fail_target_save)

    stats = orchestrator.run()

    definition = json.loads(source_path.read_text(encoding="utf-8"))
    assert [rule["rule"] for rule in definition["rules"]["dependencies"]] == [
        "source(0):target(9)"
    ]
    assert stats.errors == (1 if fallback == "save_failed" else 0)
    if fallback == "unselected":
        assert target_path.read_bytes() == stored_target
    assert orchestrator.catalogue.has_component("target", "9")
    assert not orchestrator.catalogue.has_component("target", "1")


def test_rules_only_change_is_counted_and_manual_and_ini_rules_are_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manual = {"rule": "source(0):absent(8)", "severity": "warning"}
    ini = {"rule": "source(-):absent(-)", "direction": "after", "origin": INI_RULE_ORIGIN}
    path = write_definition(tmp_path, "source", {"0": {"type": "std"}})
    write_tp2(
        tmp_path,
        "source",
        "BEGIN ~Main~ DESIGNATED 0\nFORBID_COMPONENT ~absent.tp2~ ~8~ ~Missing mod~\n",
    )
    orchestrator = synchronizer(tmp_path, monkeypatch, ("source",))
    orchestrator.run()
    definition = json.loads(path.read_text(encoding="utf-8"))
    definition["rules"] = {
        "dependencies": [manual, {**manual, "origin": TP2_RULE_ORIGIN}],
        "order": [ini],
    }
    path.write_text(json.dumps(definition), encoding="utf-8")

    stats = orchestrator.run()

    assert (stats.updated, stats.unchanged, stats.errors) == (1, 0, 0)
    assert json.loads(path.read_text(encoding="utf-8"))["rules"] == {
        "dependencies": [manual],
        "order": [ini],
    }
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report[0]["action"] == "rule_ignored"
    assert report[0]["reason"] == "mod_not_catalogued"


def test_second_pass_save_failure_is_reported_once_and_keeps_previous_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = write_definition(tmp_path, "source", {"0": {"type": "std"}})
    write_tp2(
        tmp_path,
        "source",
        "BEGIN ~Main~ DESIGNATED 0\nREQUIRE_COMPONENT ~source.tp2~ ~0~ ~Self~\n",
    )
    orchestrator = synchronizer(tmp_path, monkeypatch, ("source",))
    save = orchestrator._save_definition

    def fail_rule_save(path: Path, definition: dict) -> None:
        if "rules" in definition:
            raise OSError("Rule save failed")
        save(path, definition)

    monkeypatch.setattr(orchestrator, "_save_definition", fail_rule_save)
    observer = RecordingSyncObserver()

    stats = orchestrator.run(observer)

    # The result of the first pass is reported, then the one the rules pass turned into an error
    assert observer.finished() == [
        ("finished", "source", SyncStatus.UPDATED),
        ("finished", "source", SyncStatus.ERROR),
    ]
    assert (stats.errors, stats.updated, stats.created, stats.unchanged) == (1, 0, 0, 0)
    assert stats.results[0].status == SyncStatus.ERROR
    assert "Rule save failed" in stats.results[0].message
    assert "rules" not in json.loads(path.read_text(encoding="utf-8"))


def write_ini(root: Path, mod: str, after: str) -> None:
    path = root / "extracts" / mod / f"{mod}.ini"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"[Metadata]\nAfter = {after}\n", encoding="utf-8")


def mod_with_tp2_and_ini_rules(root: Path) -> Path:
    """Mod whose TP2 and INI both give an order rule."""
    path = write_definition(root, "source", {"0": {"type": "std"}})
    write_definition(root, "target", {"0": {"type": "std"}})
    write_tp2(root, "source", "BEGIN ~Main~ DESIGNATED 0 METADATA ~BEFORE = target~\n")
    write_ini(root, "source", "target")
    return path


def test_first_pass_writes_no_rule_not_even_the_ini_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = mod_with_tp2_and_ini_rules(tmp_path)
    orchestrator = synchronizer(tmp_path, monkeypatch, ("source",))
    # Run stopped before the rules pass
    monkeypatch.setattr(orchestrator, "_finalize_rules", lambda results, observer: [])

    orchestrator.run()

    assert "rules" not in json.loads(path.read_text(encoding="utf-8"))


def test_rules_keep_their_order_from_a_run_to_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = mod_with_tp2_and_ini_rules(tmp_path)
    observer = RecordingSyncObserver()

    synchronizer(tmp_path, monkeypatch, ("source",)).run(observer)
    first_run = path.read_text(encoding="utf-8")
    stats = synchronizer(tmp_path, monkeypatch, ("source",)).run()

    origins = [rule["origin"] for rule in json.loads(first_run)["rules"]["order"]]
    assert origins == [INI_RULE_ORIGIN, TP2_RULE_ORIGIN]
    assert ("rules", 1, 1) in observer.events
    assert path.read_text(encoding="utf-8") == first_run
    assert (stats.updated, stats.unchanged) == (0, 1)
