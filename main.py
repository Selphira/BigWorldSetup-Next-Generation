from collections.abc import Callable
import contextlib
import faulthandler
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading
from types import TracebackType

from PySide6.QtCore import (
    QLocale,
    QMessageLogContext,
    QObject,
    QTimer,
    QtMsgType,
    Signal,
    qInstallMessageHandler,
)
from PySide6.QtWidgets import QApplication, QMessageBox

from constants import (
    APP_ICON_FILE,
    APP_NAME,
    APP_ORG,
    APP_VERSION,
    CACHE_DIR,
    CATALOGUE_UPDATE_ENABLED,
    CATALOGUE_UPDATE_ENVIRONMENT_VARIABLE,
    DEBUG_LOG_ENABLED,
    INSTALLATION_TYPE_PAGE_ID,
    LOG_DIR,
    LOG_FILE_NAME,
    QUICK_INSTALL_PAGE_ID,
    RESOURCE_ROOT,
)
from core.AppServices import AppServices
from core.BackupManager import BackupError, PendingRestore
from core.CatalogueUpdateTask import CatalogueUpdateOutcome, CatalogueUpdateTask
from core.DataUpdater import DataUpdater
from core.InstallationExecutor import InstallationExecutor
from core.StateManager import StateManager
from core.TranslationManager import UI_LANGUAGES, get_supported_languages, get_translator, tr
from core.WorkerThread import TaskWorker
from ui.LanguageChoiceDialog import LanguageChoiceDialog
from ui.MainWindow import MainWindow
from ui.pages.BackupPage import BackupPage
from ui.pages.DownloadPage import DownloadPage
from ui.pages.ExtractionPage import ExtractionPage
from ui.pages.InstallationPage import InstallationPage
from ui.pages.InstallationType import InstallationTypePage
from ui.pages.InstallOrder import InstallOrderPage
from ui.pages.ModSelection import ModSelectionPage
from ui.pages.QuickInstallPage import QuickInstallPage
from ui.SplashScreen import SplashScreen
from ui.Stylesheet import apply_theme

# Format of the log file, rotated past LOG_MAX_BYTES
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
LOG_MAX_BYTES = 10 * 1024 * 1024  # 10 MB
LOG_BACKUP_COUNT = 5
# Tracebacks written by faulthandler when the interpreter itself crashes
CRASH_LOG_FILE_NAME = "crash.log"
# Log level of each kind of Qt message
QT_MESSAGE_LEVELS = {
    QtMsgType.QtDebugMsg: logging.DEBUG,
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}

# Splash progress (%) covered by the mod cache preparation
MOD_CACHE_PROGRESS_RANGE = (30, 80)
# Splash progress (%) while interrupted restorations are undone
RESTORE_RECOVERY_PROGRESS = 85


logger = logging.getLogger(__name__)
qt_logger = logging.getLogger("qt")

# Add project path to PYTHONPATH
sys.path.insert(0, str(RESOURCE_ROOT))


class ApplicationInitializer(QObject):
    """
    Initialize the application in stages chained by signals.

    The network and the cache builds run in worker threads: the event loop keeps
    running and the splash stays responsive, with a way to skip the data update.

    Signals:
        ready: MainWindow, created once every stage succeeded
        failed: An error stopped the initialization, already reported to the user
    """

    ready = Signal(object)
    failed = Signal()

    def __init__(self, app: QApplication):
        """
        Initialize application initializer.

        Args:
            app: QApplication instance
        """
        super().__init__()
        self.app = app
        self.splash: SplashScreen | None = None
        self.state: StateManager | None = None
        self.services: AppServices | None = None
        self.window: MainWindow | None = None
        self.data_updater: DataUpdater = DataUpdater()
        self._catalogue_update: CatalogueUpdateTask | None = None
        self._restore_recovery: TaskWorker | None = None

        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def start(self) -> None:
        """Start the initialization; it ends with `ready` or `failed`."""
        self._run_stage(self._start_stages)

    def shutdown(self) -> None:
        """Wait for a catalogue update thread still running at exit."""
        if self._catalogue_update:
            self._catalogue_update.wait_for_thread()

    def finish_splash(self) -> None:
        """Close splash screen and show main window."""
        if self.splash and self.window:
            self.splash.finish_with_delay(self.window, delay_ms=500)

    # ========================================
    # STAGES
    # ========================================

    def _start_stages(self) -> None:
        # The first launch language dialog must not sit behind the splash screen.
        self.state = self._initialize_state()

        self.splash = SplashScreen(APP_ICON_FILE)
        self.splash.skip_update_requested.connect(self._skip_catalogue_update)
        self.splash.set_stage(tr("app.initializing"), 5)
        # The next stages may run without returning to the event loop: they only
        # start once the splash is on screen.
        self.splash.painted.connect(lambda: self._run_stage(self._prepare_catalogue))
        self.splash.show()

    def _prepare_catalogue(self) -> None:
        self._recover_catalogue()

        if not CATALOGUE_UPDATE_ENABLED:
            logger.info(
                "Run from the sources: shipped catalogue read, update skipped "
                f"(set {CATALOGUE_UPDATE_ENVIRONMENT_VARIABLE}=1 to enable it)"
            )
            self._load_catalogue()
            return

        if self._is_installation_in_progress():
            # The run was planned against the current catalogue: never replace it meanwhile.
            logger.info("Installation in progress: catalogue update skipped")
            self._load_catalogue()
            return

        self.splash.set_stage(tr("app.checking_data_update"), 10)
        self._start_catalogue_update()

    def _start_catalogue_update(self) -> None:
        self._catalogue_update = CatalogueUpdateTask(self.data_updater)
        self._catalogue_update.status_changed.connect(self.splash.set_status)
        self._catalogue_update.progress.connect(self._on_update_data_progress)
        self._catalogue_update.finished.connect(self._on_catalogue_update_finished)

        self.splash.set_skip_update_available(True)
        self._catalogue_update.start()

    def _on_catalogue_update_finished(self, outcome: CatalogueUpdateOutcome) -> None:
        self.splash.set_skip_update_available(False)

        if outcome is CatalogueUpdateOutcome.FAILED:
            self._warn_update_failed(self._catalogue_update.errors)

        self._run_stage(self._load_catalogue)

    def _load_catalogue(self) -> None:
        self._recover_catalogue()
        self.services = AppServices.load(self.state)
        self.services.games.load_games()

        self.splash.set_stage(tr("app.loading_mods"), MOD_CACHE_PROGRESS_RANGE[0])
        self._prepare_mod_cache()

    def _load_rules(self) -> None:
        self.splash.set_stage(tr("app.loading_rules"), MOD_CACHE_PROGRESS_RANGE[1])
        mod_manager = self.services.mods
        if not self.services.rules.load_rules(mod_manager.current_language):
            self._fail(tr("error.cache_build_failed", mods_dir=str(mod_manager.mods_dir)))
            return

        self._recover_interrupted_restores()

    def _create_interface(self) -> None:
        self.splash.set_stage(tr("app.setting_up_interface"), 90)
        self.window = self._create_main_window()

        self.splash.set_stage(tr("app.ready"), 100)
        self.ready.emit(self.window)

    def _run_stage(self, stage: Callable[[], None]) -> None:
        """Run a stage, turning any error into the terminal failure."""
        try:
            stage()
        except Exception as error:
            logger.critical(f"Fatal error during initialization: {error}", exc_info=True)
            self._fail(f"Fatal error during initialization:\n\n{error}")

    def _fail(self, message: str) -> None:
        with contextlib.suppress(BaseException):
            QMessageBox.critical(self._dialog_parent(), tr("error.critical_title"), message)

        if self.splash:
            self.splash.close()

        self.failed.emit()

    def _dialog_parent(self) -> SplashScreen | None:
        """Return the parent of startup dialogs, which would otherwise open below the splash."""
        if self.splash and self.splash.isVisible():
            return self.splash

        return None

    def _initialize_state(self) -> StateManager:
        """
        Initialize state manager and core components.

        Returns:
            Initialized StateManager instance
        """
        state = StateManager()
        translator = get_translator(self.app)
        languages = [code for code, _ in get_supported_languages()]

        # The UI language comes first: it seeds the mod languages order.
        if not state.has_ui_language():
            state.set_ui_language(self._choose_ui_language(state, list(UI_LANGUAGES)))

        ui_language = state.get_ui_language()
        translator.set_language(ui_language)
        logger.info(f"UI language: {ui_language}")

        state.initialize_languages_order(languages)

        return state

    @staticmethod
    def _choose_ui_language(state: StateManager, languages: list[str]) -> str:
        """Ask for the UI language, suggesting the system one when supported."""
        system_language = QLocale.system().name()
        initial_language = (
            system_language if system_language in languages else state.get_ui_language()
        )

        dialog = LanguageChoiceDialog(languages, initial_language)
        dialog.exec()

        return dialog.selected_language()

    def _recover_catalogue(self) -> None:
        if not self.data_updater.recover_pending_update():
            raise RuntimeError("Catalogue recovery failed; backup retained")

    def _is_installation_in_progress(self) -> bool:
        """Tell whether a run waits to be resumed; an unreadable journal may hide one."""
        return InstallationExecutor.has_run_in_progress()

    # ========================================
    # INTERRUPTED RESTORATIONS
    # ========================================

    def _recover_interrupted_restores(self) -> None:
        """Offer to undo each restoration left open, then create the interface.

        A restoration the user does not undo is offered again at the next start;
        one whose journal is unreadable is reported at each start instead.
        """
        game_dirs = [
            Path(folder) for folder in self.state.get_game_folders().values() if folder
        ]
        pending = self.services.backups.pending_restores(game_dirs)
        for restore in pending:
            if restore.journal_error:
                self._report_unreadable_restore(restore)
        accepted = [
            restore
            for restore in pending
            if not restore.journal_error and self._confirm_restore_recovery(restore)
        ]
        if not accepted:
            self._create_interface()
            return

        self.splash.set_stage(tr("backup_manager.recovery.progress"), RESTORE_RECOVERY_PROGRESS)
        self._restore_recovery = TaskWorker(
            lambda _progress: self._recover_restores(accepted), expected_errors=(BackupError,)
        )
        self._restore_recovery.completed.connect(self._on_restores_recovered)
        self._restore_recovery.failed.connect(
            lambda error: self._on_restores_recovered([error])
        )
        self.services.tasks.start(self._restore_recovery)

    def _confirm_restore_recovery(self, restore: PendingRestore) -> bool:
        dialog = QMessageBox(self._dialog_parent())
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle(tr("backup_manager.recovery.title"))
        dialog.setText(
            tr(
                "backup_manager.recovery.message",
                game=str(restore.game_dir),
                path=str(restore.directory),
            )
        )
        recover_button = dialog.addButton(
            tr("backup_manager.recovery.btn_recover"), QMessageBox.ButtonRole.AcceptRole
        )
        cancel_button = dialog.addButton(tr("button.cancel"), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(recover_button)
        dialog.setEscapeButton(cancel_button)
        dialog.exec()
        return dialog.clickedButton() == recover_button

    def _report_unreadable_restore(self, restore: PendingRestore) -> None:
        QMessageBox.warning(
            self._dialog_parent(),
            tr("backup_manager.recovery.title"),
            tr(
                "backup_manager.recovery.unreadable",
                path=str(restore.directory),
                error=restore.journal_error,
            ),
        )

    def _recover_restores(self, restores: list[PendingRestore]) -> list[str]:
        """Undo each restoration, returning the messages of those that failed."""
        errors: list[str] = []
        for restore in restores:
            try:
                self.services.backups.recover_restore(restore.directory)
            except BackupError as error:
                errors.append(str(error))
        return errors

    def _on_restores_recovered(self, errors: list[str]) -> None:
        title = tr("backup_manager.recovery.title")
        if errors:
            QMessageBox.warning(self._dialog_parent(), title, "\n\n".join(errors))
        else:
            QMessageBox.information(
                self._dialog_parent(), title, tr("backup_manager.recovery.success")
            )

        self._run_stage(self._create_interface)

    # ========================================
    # CATALOGUE UPDATE FEEDBACK
    # ========================================

    def _skip_catalogue_update(self) -> None:
        if self._catalogue_update and not self._catalogue_update.cancel():
            # The new catalogue is being activated: its outcome is awaited.
            self.splash.set_skip_update_available(False)

    def _on_update_data_progress(self, progress: int) -> None:
        # Map update progress to 10-30% range
        self.splash.set_progress(10 + int(progress * 0.20))

    def _warn_update_failed(self, errors: list[str]) -> None:
        QMessageBox.warning(
            self._dialog_parent(),
            tr("warning.data_update_failed_title"),
            tr("warning.data_update_failed_detail", message="\n".join(errors)),
        )
        logger.warning("Continuing with existing data")

    # ========================================
    # CACHES
    # ========================================

    def _prepare_mod_cache(self) -> None:
        """Load or build the mod cache, then load the rules once it is ready."""
        mod_manager = self.services.mods
        mod_manager.cache_ready.connect(self._on_cache_ready)
        mod_manager.cache_error.connect(self._on_cache_error)
        mod_manager.build_progress.connect(self._on_cache_progress)
        mod_manager.build_status.connect(self.splash.set_status)

        mod_manager.prepare_cache()

    def _on_cache_progress(self, progress: int) -> None:
        start_pct, end_pct = MOD_CACHE_PROGRESS_RANGE
        self.splash.set_progress(start_pct + int(progress * (end_pct - start_pct) / 100))

    def _on_cache_ready(self, _loaded: bool) -> None:
        self._end_cache_stage()
        logger.info("Mod cache ready")
        self._run_stage(self._load_rules)

    def _on_cache_error(self, message: str) -> None:
        self._end_cache_stage()
        logger.error(f"Mod cache preparation failed: {message}")
        mods_dir = self.services.mods.mods_dir
        self._fail(tr("error.cache_build_failed", mods_dir=str(mods_dir)))

    def _end_cache_stage(self) -> None:
        """Detach from the mod cache: its first terminal signal ends the stage."""
        mod_manager = self.services.mods
        mod_manager.cache_ready.disconnect(self._on_cache_ready)
        mod_manager.cache_error.disconnect(self._on_cache_error)
        mod_manager.build_progress.disconnect(self._on_cache_progress)
        mod_manager.build_status.disconnect(self.splash.set_status)

    # ========================================
    # INTERFACE
    # ========================================

    def _create_main_window(self) -> MainWindow:
        """Create and configure main window."""
        window = MainWindow(self.state, self.services)

        pages = [
            page_class(self.state, self.services)
            for page_class in (
                InstallationTypePage,
                BackupPage,
                ModSelectionPage,
                InstallOrderPage,
                DownloadPage,
                ExtractionPage,
                InstallationPage,
                QuickInstallPage,
            )
        ]

        for page in pages:
            window.register_page(page)

        initial_page = self._get_initial_page()
        if self.services.installation.executor.is_active:
            # An open run is resumed where it was started
            quick_mode = self.state.config.quick_install.enabled
            initial_page = QUICK_INSTALL_PAGE_ID if quick_mode else "installation"
        window.show_page(initial_page)
        window.check_for_updates()

        return window

    def _get_initial_page(self) -> str:
        """Determine which page to show initially."""
        state = self.state
        if not self.services.games.is_ready(
            state.get_selected_game(),
            state.get_game_folders(),
            state.get_download_folder(),
            state.get_backup_folder(),
        ):
            return INSTALLATION_TYPE_PAGE_ID

        last_page = self.state.get_ui_current_page()
        if last_page:
            logger.info(f"Restoring last page: {last_page}")
            return last_page

        return INSTALLATION_TYPE_PAGE_ID


def setup_logging() -> None:
    """Configure application logging with file rotation and console output."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    # The root level, not only the file's, skips the DEBUG records before they are built
    file_level = logging.DEBUG if DEBUG_LOG_ENABLED else logging.INFO
    root_logger = logging.getLogger()
    root_logger.setLevel(file_level)
    root_logger.handlers.clear()

    file_handler = RotatingFileHandler(
        LOG_DIR / LOG_FILE_NAME,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setLevel(file_level)
    file_handler.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATE_FORMAT))
    root_logger.addHandler(file_handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.WARNING)
    console_handler.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATE_FORMAT))
    root_logger.addHandler(console_handler)

    logger.info(f"{APP_NAME} v{APP_VERSION} - Logging initialized")


class CrashReporter(QObject):
    """Logs every uncaught error and shows it from the interface thread.

    Python reports the errors of worker threads in those threads: a dialog may
    only be opened in the interface thread, reached through a queued signal.
    """

    error_reported = Signal(str)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.error_reported.connect(self._show_error)

        # Kept open: a crash of the interpreter itself writes its tracebacks there
        self._fault_log = open(LOG_DIR / CRASH_LOG_FILE_NAME, "a", encoding="utf-8")  # noqa: SIM115
        faulthandler.enable(self._fault_log)

    def install(self) -> None:
        """Route uncaught errors of every thread, and the Qt messages, to this reporter."""
        sys.excepthook = self._on_uncaught
        threading.excepthook = lambda args: self._on_uncaught(
            args.exc_type, args.exc_value, args.exc_traceback
        )
        qInstallMessageHandler(_log_qt_message)

    def _on_uncaught(
        self,
        exc_type: type[BaseException],
        exc_value: BaseException | None,
        exc_traceback: TracebackType | None,
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return

        logger.critical("Uncaught exception", exc_info=(exc_type, exc_value, exc_traceback))
        self.error_reported.emit(f"{exc_type.__name__}: {exc_value}")

    @staticmethod
    def _show_error(message: str) -> None:
        QMessageBox.critical(
            None, tr("error.critical_title"), tr("error.uncaught_exception", error=message)
        )


def _log_qt_message(mode: QtMsgType, _context: QMessageLogContext, message: str) -> None:
    """Write a Qt message (such as a thread destroyed while running) to the log."""
    qt_logger.log(QT_MESSAGE_LEVELS.get(mode, logging.WARNING), message)


def show_main_window(
    app: QApplication, initializer: ApplicationInitializer, window: MainWindow
) -> None:
    """Show the main window once initialized; closing it now quits the application."""
    window.show()
    initializer.finish_splash()
    app.setQuitOnLastWindowClosed(True)


def main() -> int:
    """
    Main application entry point.

    Returns:
        Exit code (0 for success, non-zero for error)
    """
    setup_logging()
    logger.info(f"Starting {APP_NAME} v{APP_VERSION}")

    try:
        app = QApplication(sys.argv)
        app.setApplicationName(APP_NAME)
        app.setApplicationVersion(APP_VERSION)
        app.setOrganizationName(APP_ORG)
        CrashReporter(app).install()
        apply_theme(app)

        # No window is open during the first stages: closing a dialog must not quit.
        app.setQuitOnLastWindowClosed(False)

        initializer = ApplicationInitializer(app)
        initializer.ready.connect(lambda window: show_main_window(app, initializer, window))
        initializer.failed.connect(lambda: app.exit(1))
        app.aboutToQuit.connect(initializer.shutdown)
        QTimer.singleShot(0, initializer.start)

        exit_code = app.exec()
        logger.info(f"Application exiting with code {exit_code}")

        return exit_code

    except Exception as e:
        logger.critical(f"Fatal error during initialization: {e}", exc_info=True)

        with contextlib.suppress(BaseException):
            QMessageBox.critical(
                None, "Critical Error", f"Fatal error during initialization:\n\n{e}"
            )

        return 1


if __name__ == "__main__":
    sys.exit(main())
