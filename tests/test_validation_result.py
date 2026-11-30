from core.ComponentReference import ComponentReference
from core.InstallSequences import SequenceValidation
from core.Rules import RuleSeverity


def ref(value: str) -> ComponentReference:
    return ComponentReference.from_string(value)


def test_error_takes_precedence_without_hiding_the_warning() -> None:
    result = SequenceValidation()
    result.add_warning(ref("a:0"))
    result.add_error(ref("a:0"))

    assert result.severity(ref("a:0")) is RuleSeverity.ERROR
    assert result.has_errors
    assert result.has_warnings


def test_indicator_per_component() -> None:
    result = SequenceValidation()
    result.add_warning(ref("b:1"))

    assert result.severity(ref("b:1")) is RuleSeverity.WARNING
    assert result.severity(ref("c:2")) is None
    assert not result.has_errors


def test_clear_forgets_every_issue() -> None:
    result = SequenceValidation()
    result.add_error(ref("a:0"))
    result.add_warning(ref("b:1"))
    result.clear()

    assert not result.has_errors and not result.has_warnings
