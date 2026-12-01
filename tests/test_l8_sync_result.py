import json
from pathlib import Path
import string

import pytest

from util.mod_sync.models.sync_result import (
    ModSyncResult,
    ReviewFinding,
    ReviewKind,
    SourceKind,
    SyncReason,
    SyncStats,
    SyncStatus,
)

I18N_DIR = Path(__file__).resolve().parents[1] / "i18n"
TRANSLATED_LANGUAGES = ("en_US", "fr_FR")


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def mod_sync_texts(language: str) -> dict:
    texts = json.loads((I18N_DIR / f"{language}.json").read_text(encoding="utf-8"))
    return texts["mod_sync"]


def test_reason_message_keeps_the_command_line_wording() -> None:
    result = ModSyncResult(
        "demo",
        SyncStatus.ERROR,
        SyncReason.ARCHIVE_NOT_OBTAINED,
        {"archive": "demo.zip"},
        detail="HTTP 404 Not Found",
    )

    assert result.message == "Archive demo.zip not obtained: HTTP 404 Not Found"
    assert str(result) == "✗ demo: error Archive demo.zip not obtained: HTTP 404 Not Found"


def test_unexpected_error_is_described_by_its_exception_alone() -> None:
    result = ModSyncResult(
        "demo", SyncStatus.ERROR, SyncReason.UNEXPECTED_ERROR, detail="disk full"
    )

    assert result.message == "disk full"


def test_concluded_result_keeps_what_the_run_learned_about_the_mod() -> None:
    finding = ReviewFinding(ReviewKind.OUTDATED, {"current": "1", "latest": "v2"})
    outline = ModSyncResult(
        "demo",
        SyncStatus.UNCHANGED,
        previous_version="1",
        version="2",
        source=SourceKind.RELEASE,
        review_findings=[finding],
    )

    result = outline.concluded(SyncStatus.ERROR, SyncReason.SAVE_FAILED, "read-only")

    assert (result.status, result.message) == (SyncStatus.ERROR, "Save failed: read-only")
    assert (result.previous_version, result.version, result.source) == (
        "1",
        "2",
        SourceKind.RELEASE,
    )
    assert result.review_findings == [finding]
    assert outline.status is SyncStatus.UNCHANGED


def test_reports_are_derived_from_the_review_findings_of_the_results() -> None:
    stats = SyncStats()
    stats.add_result(
        ModSyncResult(
            "demo",
            SyncStatus.UPDATED,
            review_findings=[
                ReviewFinding(ReviewKind.OUTDATED, {"current": "1", "latest": "v2"}),
                ReviewFinding(
                    ReviewKind.PIN_MOVED,
                    {"previous": "main@aaaaaaa", "current": "main@bbbbbbb"},
                ),
            ],
        )
    )

    assert stats.github_outdated == [("demo", "1", "v2")]
    assert stats.github_pins_advanced == [("demo", "main@aaaaaaa", "main@bbbbbbb")]
    assert "demo: 1 → v2" in stats.get_source_report()


# Every code has its key in each complete language: test_l11_i18n checks it
@pytest.mark.parametrize("language", TRANSLATED_LANGUAGES)
@pytest.mark.parametrize(("section", "codes"), [("reason", SyncReason), ("review", ReviewKind)])
def test_translations_only_use_the_arguments_of_their_code(
    language: str, section: str, codes: type[SyncReason] | type[ReviewKind]
) -> None:
    texts = mod_sync_texts(language)[section]

    unknown = {
        code.value: placeholders(texts[code.value]) - placeholders(code.template)
        for code in codes
    }

    assert {key: names for key, names in unknown.items() if names} == {}


@pytest.mark.parametrize(
    ("result", "applied"),
    [
        (ModSyncResult("m", SyncStatus.CREATED, version="1.0"), True),
        (ModSyncResult("m", SyncStatus.UPDATED, previous_version="1.0", version="2.0"), True),
        # Components updated, version unchanged
        (ModSyncResult("m", SyncStatus.UPDATED, previous_version="1.0", version="1.0"), False),
        # Version found but not written
        (ModSyncResult("m", SyncStatus.ERROR, previous_version="1.0", version="2.0"), False),
    ],
)
def test_new_version_is_applied_only_when_written_with_another_version(
    result: ModSyncResult, applied: bool
) -> None:
    assert result.new_version_applied is applied
