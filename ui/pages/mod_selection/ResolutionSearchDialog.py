"""Wait for a resolution search run off the interface thread, with a cancel button."""

from core.TranslationManager import tr
from core.ValidationOrchestrator import (
    ResolutionCancelled,
    ResolutionProposal,
    ResolutionRequest,
    ValidationOrchestrator,
)
from ui.widgets.ModalTaskDialog import ModalTaskDialog

# Wait before showing the dialog of a resolution search: a fast search shows none
RESOLUTION_SEARCH_DIALOG_DELAY_MS = 300


class ResolutionSearchDialog(ModalTaskDialog):
    """Modal wait shown once a search lasts, on a frozen request."""

    def __init__(
        self, orchestrator: ValidationOrchestrator, request: ResolutionRequest
    ) -> None:
        super().__init__(
            tr("page.selection.resolution_searching"),
            tr("page.selection.violation.keep_this_component"),
            lambda _progress, is_cancelled: orchestrator.search_resolution(
                request, is_cancelled
            ),
            ResolutionCancelled,
        )
        # A fast search ends before the dialog shows: setValue(0) starts its delay
        self.setMinimumDuration(RESOLUTION_SEARCH_DIALOG_DELAY_MS)

    def search(self) -> ResolutionProposal | None:
        """Run the search until its end; ``None`` when no transition keeps the component.

        Raises:
            ResolutionCancelled: the user cancelled the search.
        """
        return self.run_task()
