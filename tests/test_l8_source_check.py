"""L8: a source check cannot claim more than its consultation and evidence prove."""

import pytest

from util.mod_sync.models.source_check import (
    Acquisition,
    AnnouncedVersion,
    CandidateFile,
    Certainty,
    ChangeEvidence,
    ConsultationOutcome,
    EvidenceKind,
    SourceCheck,
    SourceIdentity,
    SourceProvider,
    UpdateFinding,
)

WEASEL_PAGE = "https://downloads.weaselmods.net/download/varshoon/"
ARCHIVE = CandidateFile(
    filename="Varshoon-v8.4.zip",
    download_url=f"{WEASEL_PAGE}?wpdmdl=125",
    file_id="125",
)
NEW_VERSION = ChangeEvidence(EvidenceKind.VERSION, Certainty.CONCLUSIVE, "8.4", "8.2")
SAME_VERSION = ChangeEvidence(EvidenceKind.VERSION, Certainty.CONCLUSIVE, "8.4", "8.4")
NEW_PAGE_DATE = ChangeEvidence(
    EvidenceKind.PAGE_DATE, Certainty.HINT, "2026-08-31", "2026-01-13"
)


def weasel_check(**overrides) -> SourceCheck:
    fields = {
        "identity": SourceIdentity(SourceProvider.WEASEL, WEASEL_PAGE),
        "outcome": ConsultationOutcome.SUCCEEDED,
        "finding": UpdateFinding.NEW_PUBLICATION,
        "acquisition": Acquisition.AUTOMATIC,
        "version": AnnouncedVersion("8.4", "weasel:packageinfo"),
        "candidates": (ARCHIVE,),
        "selected": ARCHIVE,
        "evidence": (NEW_VERSION,),
    }
    return SourceCheck(**(fields | overrides))


def test_new_version_on_a_constant_link_is_an_update():
    assert weasel_check().is_update


def test_certain_update_may_require_a_manual_download():
    check = weasel_check(acquisition=Acquisition.MANUAL)

    assert check.is_update
    assert check.acquisition is Acquisition.MANUAL


def test_missing_version_is_undetermined_never_unchanged():
    with pytest.raises(ValueError):
        weasel_check(finding=UpdateFinding.UNCHANGED, version=None, evidence=())

    assert not weasel_check(
        finding=UpdateFinding.UNDETERMINED, version=None, evidence=()
    ).is_update


def test_hint_alone_proves_neither_change_nor_stability():
    for finding in (UpdateFinding.NEW_PUBLICATION, UpdateFinding.UNCHANGED):
        with pytest.raises(ValueError):
            weasel_check(finding=finding, evidence=(NEW_PAGE_DATE,))


def test_finding_must_agree_with_conclusive_evidence():
    with pytest.raises(ValueError):
        weasel_check(finding=UpdateFinding.UNCHANGED, evidence=(NEW_VERSION,))
    with pytest.raises(ValueError):
        weasel_check(evidence=(SAME_VERSION,))

    unchanged = weasel_check(
        finding=UpdateFinding.UNCHANGED, evidence=(SAME_VERSION, NEW_PAGE_DATE)
    )
    assert not unchanged.is_update


def test_replaced_archive_under_same_version_is_a_content_change():
    new_hash = ChangeEvidence(EvidenceKind.SHA256, Certainty.CONCLUSIVE, "b" * 64, "a" * 64)

    check = weasel_check(
        finding=UpdateFinding.CONTENT_CHANGED, evidence=(SAME_VERSION, new_hash)
    )

    assert check.is_update


@pytest.mark.parametrize("outcome", [ConsultationOutcome.DEFERRED, ConsultationOutcome.FAILED])
def test_unanswered_check_establishes_no_finding(outcome):
    with pytest.raises(ValueError):
        weasel_check(outcome=outcome)

    assert not weasel_check(outcome=outcome, finding=UpdateFinding.UNDETERMINED).is_update


def test_selected_file_must_be_offered_by_the_source():
    other = CandidateFile(filename="Varshoon-v8.4-fr.zip")

    with pytest.raises(ValueError):
        weasel_check(selected=other)


def test_changing_source_or_variant_changes_the_cache_key():
    weasel = SourceIdentity(SourceProvider.WEASEL, WEASEL_PAGE)
    nexus_main = SourceIdentity(SourceProvider.NEXUS, "baldursgate/39", "main")
    nexus_patch = SourceIdentity(SourceProvider.NEXUS, "baldursgate/39", "patch")

    keys = {weasel.cache_key, nexus_main.cache_key, nexus_patch.cache_key}

    assert len(keys) == 3
    assert weasel.cache_key == f"weasel:{WEASEL_PAGE}"
