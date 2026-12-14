import csv
import hashlib
import html
import io
import json
import logging
import os
import re
import shutil
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Callable, TypeVar
from urllib.parse import unquote

import win32com.client
from playwright.sync_api import sync_playwright


# ============================================================
# PIM Test Delta daily-import configuration
# ============================================================

PROCESS_NAME = "Catalog_Import"
ENVIRONMENT = "Test"


def deployment_value(name: str) -> str:
    value = os.getenv(name, "")
    if not value.strip():
        raise RuntimeError(f"Private deployment value required: {name}")
    return value


# The published source has no default paths, destination, account, or mailboxes.
SOURCE_FOLDER = Path(deployment_value("CATALOG_INCOMING"))
DESTINATION_FOLDER = Path(deployment_value("CATALOG_STAGING"))
RESULTS_FOLDER = Path(deployment_value("CATALOG_RESULTS"))
LOGIN_URL = deployment_value("CATALOG_LOGIN_URL")

FILE_CONFIGS = [
    {
        "file_name": "Flip.flip",
        "error_file_name": "Flip.flip.error",
    },
    {
        "file_name": "PartAdd.part",
        "error_file_name": "PartAdd.part.error",
    },
    {
        "file_name": "Interchange.interchange",
        "error_file_name": "Interchange.interchange.error",
    },
]

for file_config in FILE_CONFIGS:
    file_config["source_file"] = (
        SOURCE_FOLDER / file_config["file_name"]
    )


# ============================================================
# Credentials
# ============================================================

USERNAME = deployment_value("CATALOG_USERNAME")
PASSWORD = deployment_value("CATALOG_PASSWORD")


# ============================================================
# Email settings
# ============================================================

COMPLETED_RUN_EMAIL_RECIPIENTS = deployment_value("CATALOG_REPORT_RECIPIENTS")
AUTOMATION_FAILURE_EMAIL_RECIPIENTS = deployment_value("CATALOG_OWNER")
EMAIL_SUBJECT_NAME = "Catalog Import"
INCLUDE_DEFAULT_OUTLOOK_SIGNATURE = True
OUTLOOK_SIGNATURE_NAME = deployment_value("CATALOG_SIGNATURE")


# ============================================================
# Timing and browser settings
# ============================================================

ELEMENT_TIMEOUT_MS = 15000
IMPORT_POPUP_TIMEOUT_MS = 10000
BROWSER_CLOSE_WAIT_SECONDS = 5
BROWSER_MAX_ATTEMPTS = 3
BROWSER_RETRY_WAIT_SECONDS = 10
INITIAL_RESULTS_WAIT_SECONDS = 15
BETWEEN_FILE_WAIT_SECONDS = 5
ZIP_SEARCH_TIMEOUT_SECONDS = 12 * 60 * 60
ZIP_SEARCH_POLL_SECONDS = 10
ZIP_STABILITY_REQUIRED_CHECKS = 2
KEEP_BROWSER_OPEN_FOR_REVIEW = False

# An error report must contain exactly one standard row for processing
# to be considered error-free. Any other row count is reported as a
# processing error condition.
EXPECTED_ERROR_FREE_ROW_COUNT = 1
HASH_CHUNK_SIZE = 1024 * 1024


# ============================================================
# Project folders and run information
# ============================================================

PROJECT_FOLDER = Path(__file__).resolve().parent
LOG_FOLDER = PROJECT_FOLDER / "logs"
SCREENSHOT_FOLDER = PROJECT_FOLDER / "screenshots"

LOG_FOLDER.mkdir(exist_ok=True)
SCREENSHOT_FOLDER.mkdir(exist_ok=True)

LOG_FILE = LOG_FOLDER / "delta_daily_automation.log"
FILE_STATE_FILE = LOG_FOLDER / "delta_daily_file_state.json"
LEGACY_FILE_STATE_FILE = LOG_FOLDER / "flip_file_state.json"

RUN_STARTED_AT = datetime.now()
RUN_ID = (
    RUN_STARTED_AT.strftime("%Y%m%d_%H%M%S")
    + "_"
    + uuid.uuid4().hex[:8]
)


# ============================================================
# Logging
# ============================================================

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)

console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(
    logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s"
    )
)
logging.getLogger().addHandler(console_handler)


# ============================================================
# General helpers
# ============================================================

T = TypeVar("T")


class ErrorReportNotGeneratedError(RuntimeError):
    def __init__(
        self,
        input_file_name: str,
        error_file_name: str,
        matching_zip_path: Path | None,
    ) -> None:
        self.input_file_name = input_file_name
        self.error_file_name = error_file_name
        self.matching_zip_path = matching_zip_path

        if matching_zip_path is not None:
            message = (
                f"The exact result ZIP was found for {input_file_name}, "
                f"but required error report {error_file_name} was not "
                f"generated in that same ZIP within "
                f"{ZIP_SEARCH_TIMEOUT_SECONDS // 60} minutes. "
                f"Matching ZIP: {matching_zip_path}"
            )
        else:
            message = (
                f"No stable, valid result ZIP containing the exact "
                f"imported file {input_file_name} and required error "
                f"report {error_file_name} was found within "
                f"{ZIP_SEARCH_TIMEOUT_SECONDS // 60} minutes."
            )

        super().__init__(message)


def format_datetime(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def format_duration(
    start_time: datetime,
    end_time: datetime,
) -> str:
    total_seconds = max(
        0,
        int((end_time - start_time).total_seconds()),
    )
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def make_safe_file_name(value: str) -> str:
    safe_value = re.sub(r"[^A-Za-z0-9_]+", "_", value)
    return safe_value.strip("_").lower()


def validate_configuration() -> None:
    if not USERNAME or not PASSWORD:
        raise RuntimeError("PIM credentials are not configured.")


# ============================================================
# Source-file processing state
# ============================================================

def format_file_modified_time(mtime_ns: int | None) -> str:
    if mtime_ns is None:
        return "No previous successful processing"

    return datetime.fromtimestamp(
        mtime_ns / 1_000_000_000
    ).strftime("%Y-%m-%d %H:%M:%S")


def get_source_state_key(source_file: Path) -> str:
    return str(source_file).casefold()


def load_file_state() -> dict:
    state_file_path = FILE_STATE_FILE

    if (
        not state_file_path.exists()
        and LEGACY_FILE_STATE_FILE.exists()
    ):
        state_file_path = LEGACY_FILE_STATE_FILE
        logging.info(
            "Loading the earlier Flip state for migration: %s",
            state_file_path,
        )

    if not state_file_path.exists():
        logging.info(
            "No source-file state exists. Configured files will be "
            "processed."
        )
        return {"source_files": {}}

    with state_file_path.open(
        "r",
        encoding="utf-8",
    ) as state_file:
        state = json.load(state_file)

    if not isinstance(state, dict):
        raise ValueError("The source-file state must be an object.")

    source_files = state.get("source_files")

    if not isinstance(source_files, dict):
        raise ValueError(
            "The source-file state must contain a "
            "'source_files' object."
        )

    return state


def save_file_state(state: dict) -> None:
    temporary_file = FILE_STATE_FILE.with_suffix(".tmp")

    with temporary_file.open(
        "w",
        encoding="utf-8",
    ) as state_file:
        json.dump(
            state,
            state_file,
            indent=2,
            sort_keys=True,
        )
        state_file.write("\n")

    temporary_file.replace(FILE_STATE_FILE)


def inspect_source_file_modification(
    state: dict,
    source_file: Path,
) -> dict:
    if not source_file.is_file():
        raise FileNotFoundError(
            f"Source file does not exist: {source_file}"
        )

    current_mtime_ns = source_file.stat().st_mtime_ns
    previous_entry = state["source_files"].get(
        get_source_state_key(source_file)
    )
    previous_mtime_ns = (
        previous_entry.get("mtime_ns")
        if isinstance(previous_entry, dict)
        else None
    )

    return {
        "current_mtime_ns": current_mtime_ns,
        "previous_mtime_ns": previous_mtime_ns,
        "current_modified": format_file_modified_time(
            current_mtime_ns
        ),
        "previous_modified": format_file_modified_time(
            previous_mtime_ns
        ),
        "previous_entry": previous_entry or {},
        "should_process": (
            previous_mtime_ns is None
            or current_mtime_ns != previous_mtime_ns
        ),
    }


def mark_source_file_as_processed(
    state: dict,
    source_file: Path,
    modification_info: dict,
    result_zip_path: Path,
    zip_input_member_name: str,
    input_file_sha256: str,
    error_member_name: str,
    error_row_count: int,
    contains_errors: bool,
) -> None:
    state["source_files"][
        get_source_state_key(source_file)
    ] = {
        "path": str(source_file),
        "mtime_ns": modification_info["current_mtime_ns"],
        "last_modified": modification_info["current_modified"],
        "processed_at": format_datetime(datetime.now()),
        "run_id": RUN_ID,
        "result": (
            "COMPLETED_WITH_ERRORS"
            if contains_errors
            else "COMPLETED_WITHOUT_ERRORS"
        ),
        "error_report_produced": True,
        "error_report": error_member_name,
        "error_row_count": error_row_count,
        "result_zip": str(result_zip_path),
        "zip_stability_and_integrity": "PASSED",
        "zip_input_member": zip_input_member_name,
        "input_file_sha256": input_file_sha256,
    }

    save_file_state(state)
    logging.info(
        "Recorded successful processing state for %s.",
        source_file,
    )


def wait_before_closing_browser(
    run_name: str,
    browser,
    wait_seconds: int = BROWSER_CLOSE_WAIT_SECONDS,
) -> None:
    if browser is None:
        return

    if wait_seconds > 0:
        logging.info(
            "[%s] Waiting %s seconds before closing browser.",
            run_name,
            wait_seconds,
        )
        time.sleep(wait_seconds)

    try:
        browser.close()
        logging.info("[%s] Browser closed.", run_name)
    except Exception:
        logging.exception(
            "[%s] Browser could not be closed cleanly.",
            run_name,
        )


# ============================================================
# File copy
# ============================================================

def copy_delta_file(
    source_file: Path,
    file_name: str,
) -> Path:
    destination_file = DESTINATION_FOLDER / file_name

    if not source_file.is_file():
        raise FileNotFoundError(
            f"Source file does not exist: {source_file}"
        )

    if not DESTINATION_FOLDER.is_dir():
        raise NotADirectoryError(
            "Destination folder does not exist: "
            f"{DESTINATION_FOLDER}"
        )

    logging.info("Copying source file: %s", source_file)
    logging.info("Destination file: %s", destination_file)

    shutil.copy2(source_file, destination_file)

    if not destination_file.is_file():
        raise FileNotFoundError(
            "Copied file was not found at destination: "
            f"{destination_file}"
        )

    source_size = source_file.stat().st_size
    destination_size = destination_file.stat().st_size

    if source_size != destination_size:
        raise IOError(
            "Copied file size does not match the source file. "
            f"Source size: {source_size}; "
            f"destination size: {destination_size}."
        )

    logging.info(
        "%s was copied and verified successfully.",
        file_name,
    )
    return destination_file


# ============================================================
# PIM Test Catalog Import browser automation
# ============================================================

def _run_import_catalog_report_once(
    file_name: str,
    attempt_number: int,
) -> tuple[Path | None, float]:
    phase_name = "Browser Automation"
    run_name = (
        f"{PROCESS_NAME} - {file_name} - browser attempt "
        f"{attempt_number} of {BROWSER_MAX_ATTEMPTS}"
    )
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    safe_run_name = make_safe_file_name(run_name)

    success_screenshot_path = (
        SCREENSHOT_FOLDER
        / f"{safe_run_name}_success_{timestamp}.png"
    )
    error_screenshot_path = (
        SCREENSHOT_FOLDER
        / f"{safe_run_name}_error_{timestamp}.png"
    )

    current_step_number = ""
    current_step_name = ""
    browser = None
    page = None
    starting_report_call_confirmed = False
    starting_report_call_confirmed_at = None

    with sync_playwright() as playwright:

        def perform_step(
            step_number: str,
            step_name: str,
            action: Callable[[], T],
            success_message: str,
        ) -> T:
            nonlocal current_step_number
            nonlocal current_step_name

            current_step_number = step_number
            current_step_name = step_name
            logging.info(
                "[%s] %s - %s started.",
                run_name,
                step_number,
                step_name,
            )

            result = action()

            logging.info(
                "[%s] %s - %s: %s",
                run_name,
                step_number,
                step_name,
                success_message,
            )
            return result

        try:
            browser = perform_step(
                "B01",
                "Launch Chromium",
                lambda: playwright.chromium.launch(headless=False),
                "Chromium launched successfully.",
            )

            page = perform_step(
                "B02",
                "Create browser page",
                lambda: browser.new_page(),
                "Browser page created successfully.",
            )

            perform_step(
                "B03",
                "Open PIM login page",
                lambda: page.goto(LOGIN_URL),
                "PIM login page opened.",
            )

            def fill_username() -> None:
                username_box = page.get_by_role(
                    "textbox",
                    name="User Name",
                )
                username_box.wait_for(
                    state="visible",
                    timeout=ELEMENT_TIMEOUT_MS,
                )
                username_box.click()
                username_box.fill(USERNAME)

            perform_step(
                "B04",
                "Fill username",
                fill_username,
                "Username filled successfully.",
            )

            def fill_password() -> None:
                password_box = page.get_by_role(
                    "textbox",
                    name="Password",
                )
                password_box.wait_for(
                    state="visible",
                    timeout=ELEMENT_TIMEOUT_MS,
                )
                password_box.click()
                password_box.fill(PASSWORD)

            perform_step(
                "B05",
                "Fill password",
                fill_password,
                "Password filled successfully.",
            )

            perform_step(
                "B06",
                "Click Log In",
                lambda: page.get_by_role(
                    "button",
                    name="Log In",
                ).click(),
                "Log In button clicked successfully.",
            )

            perform_step(
                "B07",
                "Confirm login success",
                lambda: page.wait_for_url(
                    "**/Home",
                    timeout=ELEMENT_TIMEOUT_MS,
                ),
                "Login confirmed successfully.",
            )

            page.wait_for_timeout(2000)

            def click_tools() -> None:
                tools_menu = page.get_by_role(
                    "menuitem",
                    name="Tools",
                )
                tools_menu.wait_for(
                    state="visible",
                    timeout=ELEMENT_TIMEOUT_MS,
                )
                tools_menu.click()

            perform_step(
                "B08",
                "Click Tools menu",
                click_tools,
                "Tools menu clicked successfully.",
            )

            page.wait_for_timeout(1000)

            def open_administrator_reports() -> None:
                reports_link = page.get_by_role(
                    "link",
                    name="Administrator Reports",
                )
                reports_link.wait_for(
                    state="visible",
                    timeout=ELEMENT_TIMEOUT_MS,
                )
                reports_link.click()

            perform_step(
                "B09",
                "Open Administrator Reports",
                open_administrator_reports,
                "Administrator Reports opened successfully.",
            )

            page.wait_for_timeout(3000)

            def open_report_type_dropdown() -> None:
                report_type_dropdown = page.locator("div").filter(
                    has_text=re.compile(r"^Report Type$")
                )
                report_type_dropdown.wait_for(
                    state="visible",
                    timeout=ELEMENT_TIMEOUT_MS,
                )
                report_type_dropdown.click()

            perform_step(
                "B10",
                "Open Report Type dropdown",
                open_report_type_dropdown,
                "Report Type dropdown opened successfully.",
            )

            page.wait_for_timeout(1000)

            def select_import_catalog() -> None:
                import_catalog_option = page.get_by_role(
                    "option",
                    name="Import Catalog",
                )
                import_catalog_option.wait_for(
                    state="visible",
                    timeout=ELEMENT_TIMEOUT_MS,
                )
                import_catalog_option.click()

            perform_step(
                "B11",
                "Select Import Catalog",
                select_import_catalog,
                "Import Catalog selected successfully.",
            )

            page.wait_for_timeout(1000)

            def click_run() -> None:
                run_button = page.get_by_role(
                    "button",
                    name="Run",
                )
                run_button.wait_for(
                    state="visible",
                    timeout=ELEMENT_TIMEOUT_MS,
                )
                run_button.click()

            perform_step(
                "B12",
                "Click Run",
                click_run,
                "Run button clicked successfully.",
            )

            def validate_starting_report_call() -> None:
                starting_report_message = page.get_by_text(
                    "Starting Report Call",
                    exact=False,
                )
                starting_report_message.wait_for(
                    state="visible",
                    timeout=IMPORT_POPUP_TIMEOUT_MS,
                )

            perform_step(
                "B13",
                "Validate Starting Report Call",
                validate_starting_report_call,
                "'Starting Report Call' appeared.",
            )
            starting_report_call_confirmed = True
            starting_report_call_confirmed_at = time.monotonic()

            success_screenshot_result = success_screenshot_path
            try:
                page.screenshot(
                    path=str(success_screenshot_path),
                    full_page=True,
                )
                logging.info(
                    "[%s] B14 - Save success screenshot: Success "
                    "screenshot saved: %s",
                    run_name,
                    success_screenshot_path,
                )
            except Exception:
                success_screenshot_result = None
                logging.exception(
                    "[%s] B14 - Could not save the success screenshot. "
                    "The import remains confirmed because 'Starting "
                    "Report Call' appeared; no retry will be started for "
                    "a screenshot-only failure.",
                    run_name,
                )

            logging.info(
                "[%s] %s completed successfully.",
                phase_name,
                run_name,
            )

            if KEEP_BROWSER_OPEN_FOR_REVIEW:
                print("Press ENTER to begin browser closing.")
                input()

            return (
                success_screenshot_result,
                starting_report_call_confirmed_at,
            )

        except Exception as error:
            screenshot_was_saved = False

            if page is not None:
                try:
                    page.screenshot(
                        path=str(error_screenshot_path),
                        full_page=True,
                    )
                    screenshot_was_saved = True
                except Exception:
                    logging.exception(
                        "[%s] Could not save error screenshot.",
                        run_name,
                    )

            screenshot_detail = (
                f" Error screenshot: {error_screenshot_path}"
                if screenshot_was_saved
                else ""
            )
            raise RuntimeError(
                f"Browser automation failed during "
                f"{current_step_number} - {current_step_name}: "
                f"{error}.{screenshot_detail}"
            ) from error

        finally:
            wait_before_closing_browser(
                run_name,
                browser,
                (
                    BROWSER_CLOSE_WAIT_SECONDS
                    if starting_report_call_confirmed
                    else 0
                ),
            )


def run_import_catalog_report(
    file_name: str,
) -> tuple[Path | None, float]:
    last_error = None

    for attempt_number in range(1, BROWSER_MAX_ATTEMPTS + 1):
        logging.info(
            "Starting complete browser automation attempt %s of %s "
            "for %s.",
            attempt_number,
            BROWSER_MAX_ATTEMPTS,
            file_name,
        )

        try:
            (
                screenshot_path,
                starting_report_call_confirmed_at,
            ) = _run_import_catalog_report_once(
                file_name,
                attempt_number,
            )
            logging.info(
                "Browser automation attempt %s of %s for %s was "
                "confirmed by the 'Starting Report Call' message.",
                attempt_number,
                BROWSER_MAX_ATTEMPTS,
                file_name,
            )
            return (
                screenshot_path,
                starting_report_call_confirmed_at,
            )
        except Exception as error:
            last_error = error
            logging.exception(
                "Complete browser automation attempt %s of %s failed "
                "for %s.",
                attempt_number,
                BROWSER_MAX_ATTEMPTS,
                file_name,
            )

            if attempt_number < BROWSER_MAX_ATTEMPTS:
                logging.info(
                    "Waiting %s seconds before retrying the complete "
                    "browser process for %s. Retrying can submit the "
                    "import again if the previous attempt actually "
                    "started but its confirmation was not detected.",
                    BROWSER_RETRY_WAIT_SECONDS,
                    file_name,
                )
                time.sleep(BROWSER_RETRY_WAIT_SECONDS)

    raise RuntimeError(
        f"Browser automation failed for {file_name} after "
        f"{BROWSER_MAX_ATTEMPTS} complete attempts. Last failure: "
        f"{last_error}"
    ) from last_error


# ============================================================
# Import results ZIP inspection
# ============================================================

def get_candidate_zip_files(
    created_or_modified_after: float,
) -> list[Path]:
    if not RESULTS_FOLDER.is_dir():
        raise NotADirectoryError(
            f"Import results folder does not exist: {RESULTS_FOLDER}"
        )

    candidates = []

    for path in RESULTS_FOLDER.iterdir():
        if not path.is_file():
            continue

        if "~import.zip" not in path.name.casefold():
            continue

        try:
            file_stat = path.stat()
        except OSError:
            logging.exception(
                "Could not read ZIP metadata: %s",
                path,
            )
            continue

        recent_timestamp = max(
            file_stat.st_ctime,
            file_stat.st_mtime,
        )

        if recent_timestamp >= created_or_modified_after:
            candidates.append(path)

    return sorted(
        candidates,
        key=lambda item: max(
            item.stat().st_ctime,
            item.stat().st_mtime,
        ),
        reverse=True,
    )


def find_zip_member_name(
    zip_file: zipfile.ZipFile,
    target_file_name: str,
) -> str | None:
    for member in zip_file.infolist():
        member_name = PurePosixPath(member.filename).name

        if member_name.casefold() == target_file_name.casefold():
            return member.filename

    return None


def zip_file_is_stable(
    zip_path: Path,
    observations: dict[str, dict],
) -> tuple[bool, str | None]:
    file_stat = zip_path.stat()
    current_fingerprint = (
        file_stat.st_size,
        file_stat.st_mtime_ns,
    )
    observation_key = str(zip_path).casefold()
    previous_observation = observations.get(observation_key)

    if previous_observation is None:
        observations[observation_key] = {
            "fingerprint": current_fingerprint,
            "unchanged_checks": 1,
        }
        stability_message = (
            "%s: Initial stability check recorded a size of %s bytes "
            "and a last-modified time of %s. A second unchanged check "
            "is required."
            % (
                zip_path.name,
                file_stat.st_size,
                format_file_modified_time(file_stat.st_mtime_ns),
            )
        )
        return (
            ZIP_STABILITY_REQUIRED_CHECKS <= 1,
            stability_message,
        )

    if previous_observation["fingerprint"] != current_fingerprint:
        observations[observation_key] = {
            "fingerprint": current_fingerprint,
            "unchanged_checks": 1,
        }
        stability_message = (
            "%s changed since the previous stability check. Its "
            "current size is %s bytes and its last-modified time is "
            "%s. A second unchanged check is required."
            % (
                zip_path.name,
                file_stat.st_size,
                format_file_modified_time(file_stat.st_mtime_ns),
            )
        )
        return (
            ZIP_STABILITY_REQUIRED_CHECKS <= 1,
            stability_message,
        )

    unchanged_checks = (
        previous_observation["unchanged_checks"] + 1
    )
    previous_observation["unchanged_checks"] = unchanged_checks

    if unchanged_checks < ZIP_STABILITY_REQUIRED_CHECKS:
        stability_message = (
            "%s has been unchanged for %s of %s required checks."
            % (
                zip_path.name,
                unchanged_checks,
                ZIP_STABILITY_REQUIRED_CHECKS,
            )
        )
        return False, stability_message

    logging.info(
        "%s passed the stability check. Its size and last-modified "
        "time remained unchanged since the previous check.",
        zip_path.name,
    )
    return True, None


def zip_file_passes_integrity_check(
    zip_file: zipfile.ZipFile,
    zip_path: Path,
) -> bool:
    failed_member_name = zip_file.testzip()

    if failed_member_name is not None:
        logging.info(
            "%s failed its ZIP CRC integrity check at member %s. "
            "It will not be accepted yet.",
            zip_path.name,
            failed_member_name,
        )
        return False

    logging.info(
        "%s passed the complete ZIP CRC integrity check.",
        zip_path.name,
    )
    return True


def calculate_file_sha256(file_path: Path) -> str:
    file_hash = hashlib.sha256()

    with file_path.open("rb") as file_handle:
        while True:
            chunk = file_handle.read(HASH_CHUNK_SIZE)

            if not chunk:
                break

            file_hash.update(chunk)

    return file_hash.hexdigest()


def calculate_zip_member_sha256(
    zip_file: zipfile.ZipFile,
    member_name: str,
) -> str:
    member_hash = hashlib.sha256()

    with zip_file.open(member_name, "r") as member_file:
        while True:
            chunk = member_file.read(HASH_CHUNK_SIZE)

            if not chunk:
                break

            member_hash.update(chunk)

    return member_hash.hexdigest()


def zip_input_matches_copied_file(
    zip_file: zipfile.ZipFile,
    zip_path: Path,
    input_member_name: str,
    expected_input_size: int,
    expected_input_sha256: str,
) -> bool:
    member_info = zip_file.getinfo(input_member_name)

    if member_info.file_size != expected_input_size:
        logging.info(
            "%s contains %s, but its size does not match the copied "
            "file. ZIP size: %s; copied-file size: %s.",
            zip_path.name,
            input_member_name,
            member_info.file_size,
            expected_input_size,
        )
        return False

    member_sha256 = calculate_zip_member_sha256(
        zip_file,
        input_member_name,
    )

    if member_sha256 != expected_input_sha256:
        logging.info(
            "%s contains %s with the expected size, but its SHA-256 "
            "checksum does not match the copied file.",
            zip_path.name,
            input_member_name,
        )
        return False

    return True


def find_recent_result_zip(
    created_or_modified_after: float,
    input_file_name: str,
    expected_input_size: int,
    expected_input_sha256: str,
    error_file_name: str,
    search_deadline: float,
) -> tuple[Path, str, str, bytes]:
    latest_candidate_count = 0
    latest_matching_zip_path = None
    latest_matching_zip_mtime_ns = -1
    candidate_observations = {}
    search_pass_number = 0

    while True:
        search_pass_number += 1
        pending_stability_messages = []
        candidates = get_candidate_zip_files(
            created_or_modified_after
        )
        latest_candidate_count = len(candidates)

        candidate_label = (
            "candidate"
            if latest_candidate_count == 1
            else "candidates"
        )
        all_candidates_were_seen_before = (
            bool(candidates)
            and all(
                str(candidate).casefold()
                in candidate_observations
                for candidate in candidates
            )
        )

        if search_pass_number == 1:
            logging.info(
                "Initial ZIP search found %s recent ZIP %s in %s.",
                latest_candidate_count,
                candidate_label,
                RESULTS_FOLDER,
            )
        elif (
            latest_candidate_count == 1
            and all_candidates_were_seen_before
        ):
            logging.info(
                "ZIP stability recheck found the same recent ZIP "
                "candidate in %s: %s.",
                RESULTS_FOLDER,
                candidates[0].name,
            )
        elif all_candidates_were_seen_before:
            logging.info(
                "ZIP stability recheck found the same %s recent ZIP "
                "candidates in %s.",
                latest_candidate_count,
                RESULTS_FOLDER,
            )
        else:
            logging.info(
                "Follow-up ZIP search found %s recent ZIP %s in %s.",
                latest_candidate_count,
                candidate_label,
                RESULTS_FOLDER,
            )

        for zip_path in candidates:
            try:
                (
                    zip_is_stable,
                    pending_stability_message,
                ) = zip_file_is_stable(
                    zip_path,
                    candidate_observations,
                )

                if not zip_is_stable:
                    if pending_stability_message:
                        pending_stability_messages.append(
                            pending_stability_message
                        )
                    continue

                with zipfile.ZipFile(zip_path, "r") as zip_file:
                    input_member_name = find_zip_member_name(
                        zip_file,
                        input_file_name,
                    )

                    if input_member_name is None:
                        logging.info(
                            "%s does not contain imported file %s. "
                            "It is not the correct result ZIP.",
                            zip_path.name,
                            input_file_name,
                        )
                        continue

                    if not zip_input_matches_copied_file(
                        zip_file=zip_file,
                        zip_path=zip_path,
                        input_member_name=input_member_name,
                        expected_input_size=expected_input_size,
                        expected_input_sha256=expected_input_sha256,
                    ):
                        logging.info(
                            "%s has the correct input filename but not "
                            "the same file contents. It is not the "
                            "correct result ZIP.",
                            zip_path.name,
                        )
                        continue

                    if not zip_file_passes_integrity_check(
                        zip_file,
                        zip_path,
                    ):
                        continue

                    zip_mtime_ns = zip_path.stat().st_mtime_ns
                    if zip_mtime_ns > latest_matching_zip_mtime_ns:
                        latest_matching_zip_path = zip_path
                        latest_matching_zip_mtime_ns = zip_mtime_ns

                    error_member_name = find_zip_member_name(
                        zip_file,
                        error_file_name,
                    )

                    if error_member_name is None:
                        logging.info(
                            "Verified exact imported-file contents for "
                            "%s inside stable, valid result ZIP %s, but "
                            "required error report %s is not in that "
                            "same ZIP yet. The ZIP is not accepted as a "
                            "completed result; checking will continue.",
                            input_member_name,
                            zip_path,
                            error_file_name,
                        )
                        continue

                    error_file_bytes = zip_file.read(error_member_name)

                    logging.info(
                        "Verified exact imported-file contents for %s "
                        "and found error report %s inside the same "
                        "result ZIP: %s.",
                        input_member_name,
                        error_member_name,
                        zip_path,
                    )
                return (
                    zip_path,
                    input_member_name,
                    error_member_name,
                    error_file_bytes,
                )

            except (OSError, zipfile.BadZipFile, RuntimeError):
                # A newly created ZIP may still be in the process of
                # being written. Log it and allow the next poll to retry.
                logging.exception(
                    "Could not inspect ZIP yet: %s",
                    zip_path,
                )

        remaining_seconds = search_deadline - time.monotonic()

        if remaining_seconds <= 0:
            break

        wait_seconds = min(
            ZIP_SEARCH_POLL_SECONDS,
            remaining_seconds,
        )
        retry_message = (
            f"No fully verified result ZIP containing both the exact "
            f"imported file {input_file_name} and required error report "
            f"{error_file_name} is ready yet. "
            f"Checking again after at least {wait_seconds:.0f} "
            f"seconds."
        )

        if pending_stability_messages:
            logging.info(
                "%s %s",
                " ".join(pending_stability_messages),
                retry_message,
            )
        else:
            logging.info(retry_message)

        time.sleep(wait_seconds)

    logging.error(
        "Result verification timed out after %s minutes for %s. "
        "Required error report: %s. Exact matching ZIP found: %s. "
        "Recent ZIP candidates checked during the last poll: %s. "
        "Folder: %s",
        ZIP_SEARCH_TIMEOUT_SECONDS // 60,
        input_file_name,
        error_file_name,
        latest_matching_zip_path or "No",
        latest_candidate_count,
        RESULTS_FOLDER,
    )
    raise ErrorReportNotGeneratedError(
        input_file_name=input_file_name,
        error_file_name=error_file_name,
        matching_zip_path=latest_matching_zip_path,
    )


def decode_error_file(error_file_bytes: bytes) -> str:
    # import results error files may be UTF-16. If UTF-16 bytes are
    # incorrectly decoded as a single-byte encoding, the CR and LF
    # bytes are separated by NUL characters and one line can be
    # mistakenly counted as multiple CSV rows.
    if error_file_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return error_file_bytes.decode("utf-16")

    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return error_file_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue

    return error_file_bytes.decode("utf-8", errors="replace")


def count_error_file_rows(error_file_bytes: bytes) -> int:
    error_file_text = decode_error_file(error_file_bytes)
    reader = csv.reader(io.StringIO(error_file_text, newline=""))
    return sum(1 for _ in reader)


# ============================================================
# Outlook email
# ============================================================

def send_outlook_email(
    recipients: str,
    subject: str,
    body: str,
    attachment_paths: list[Path] | None = None,
) -> None:
    outlook = win32com.client.Dispatch("Outlook.Application")
    mail = outlook.CreateItem(0)
    mail.To = recipients
    mail.Subject = subject
    mail.BodyFormat = 2  # Outlook HTML format

    signature_html = ""
    signature_images = []

    if INCLUDE_DEFAULT_OUTLOOK_SIGNATURE:
        try:
            (
                signature_html,
                signature_images,
            ) = load_outlook_signature()
        except Exception:
            logging.exception(
                "Could not load the default Outlook signature. "
                "The email will be sent without it."
            )

    mail.HTMLBody = combine_email_body_with_signature(
        body,
        signature_html,
    )

    for attachment_path in attachment_paths or []:
        if not attachment_path.is_file():
            raise FileNotFoundError(
                "Email attachment does not exist: "
                f"{attachment_path}"
            )

        mail.Attachments.Add(str(attachment_path))

    for image_path, content_id in signature_images:
        try:
            image_attachment = mail.Attachments.Add(str(image_path))
            image_attachment.PropertyAccessor.SetProperty(
                (
                    "http://schemas.microsoft.com/mapi/"
                    "proptag/0x3712001F"
                ),
                content_id,
            )
            image_attachment.PropertyAccessor.SetProperty(
                (
                    "http://schemas.microsoft.com/mapi/"
                    "proptag/0x7FFE000B"
                ),
                True,
            )
        except Exception:
            # A signature image must never prevent the report email from
            # being sent.
            logging.exception(
                "Could not embed Outlook signature image: %s",
                image_path,
            )

    mail.Send()
    logging.info(
        "Email sent to %s with subject: %s",
        recipients,
        subject,
    )


def read_signature_html(signature_file: Path) -> str:
    signature_bytes = signature_file.read_bytes()

    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return signature_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue

    return signature_bytes.decode("utf-8", errors="replace")


def load_outlook_signature() -> tuple[str, list[tuple[Path, str]]]:
    app_data = os.environ.get("APPDATA")

    if not app_data:
        logging.warning(
            "APPDATA is unavailable. Outlook signature was not added."
        )
        return "", []

    signature_folder = Path(app_data) / "Microsoft" / "Signatures"
    signature_file = (
        signature_folder / f"{OUTLOOK_SIGNATURE_NAME}.htm"
    )

    if not signature_file.is_file():
        signature_candidates = sorted(
            signature_folder.glob("*.htm"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )

        if not signature_candidates:
            logging.warning(
                "No Outlook HTML signature was found in %s.",
                signature_folder,
            )
            return "", []

        signature_file = signature_candidates[0]
        logging.warning(
            "Configured Outlook signature was not found. Using %s.",
            signature_file.name,
        )

    signature_document = read_signature_html(signature_file)
    style_blocks = "".join(
        re.findall(
            r"<style\b[^>]*>.*?</style>",
            signature_document,
            flags=re.IGNORECASE | re.DOTALL,
        )
    )
    body_match = re.search(
        r"<body\b[^>]*>(.*?)</body>",
        signature_document,
        flags=re.IGNORECASE | re.DOTALL,
    )
    signature_body = (
        body_match.group(1)
        if body_match is not None
        else signature_document
    )

    signature_images_by_path = {}
    source_pattern = re.compile(
        r"(?P<prefix>\bsrc\s*=\s*['\"])(?P<source>[^'\"]+)"
        r"(?P<suffix>['\"])",
        flags=re.IGNORECASE,
    )

    def replace_local_image(match: re.Match) -> str:
        source = html.unescape(match.group("source"))

        if source.casefold().startswith(
            ("cid:", "data:", "http://", "https://")
        ):
            return match.group(0)

        relative_path = Path(
            unquote(source).replace("/", os.sep)
        )
        image_path = signature_file.parent / relative_path

        if not image_path.is_file():
            return match.group(0)

        path_key = str(image_path.resolve()).casefold()
        content_id = signature_images_by_path.get(path_key)

        if content_id is None:
            content_id = (
                f"pim_signature_{len(signature_images_by_path) + 1}_"
                f"{uuid.uuid4().hex[:8]}@outlook"
            )
            signature_images_by_path[path_key] = content_id

        return (
            match.group("prefix")
            + "cid:"
            + content_id
            + match.group("suffix")
        )

    signature_body = source_pattern.sub(
        replace_local_image,
        signature_body,
    )
    signature_images = [
        (Path(path_key), content_id)
        for path_key, content_id in signature_images_by_path.items()
    ]

    logging.info("Using Outlook signature: %s", signature_file.name)
    return style_blocks + signature_body, signature_images


def combine_email_body_with_signature(
    body_html: str,
    signature_html: str,
) -> str:
    if not signature_html:
        return body_html

    return body_html + "<br><br>" + signature_html


def get_email_attachments(results: list[dict]) -> list[Path]:
    attachments_by_path = {}

    for result in results:
        zip_path = result.get("result_zip_path")

        if isinstance(zip_path, Path) and zip_path.is_file():
            attachments_by_path[str(zip_path).casefold()] = zip_path

    return list(attachments_by_path.values())


def format_file_results(results: list[dict]) -> str:
    result_sections = []

    for index, result in enumerate(results, start=1):
        error_member_name = result.get("error_member_name")
        error_row_count = result.get("error_row_count")
        if error_member_name is not None:
            error_report_display = error_member_name
        elif result.get("failure_reason") == "ERROR REPORT NOT GENERATED":
            error_report_display = (
                "Not generated (required: "
                f"{result.get('expected_error_file_name')})"
            )
        else:
            error_report_display = "Not applicable"
        error_row_count_display = (
            error_row_count
            if error_row_count is not None
            else "Not applicable"
        )
        heading = html.escape(
            f"{index}. [{result['status']}] {result['file_name']}"
        )
        detail_lines = [
            f"Source: {result['source_file']}",
            (
                "Current last modified: "
                f"{result.get('current_modified', 'Unavailable')}"
            ),
            (
                "Previously processed version: "
                f"{result.get('previous_modified', 'Unavailable')}"
            ),
            (
                "Destination: "
                f"{result.get('destination_file') or 'Not copied'}"
            ),
            (
                "import results ZIP: "
                f"{result.get('result_zip_path') or 'Not applicable'}"
            ),
            (
                "ZIP stability and integrity: "
                f"{result.get('zip_integrity_verification') or 'Not applicable'}"
            ),
            (
                "Verified input in ZIP: "
                f"{result.get('zip_input_verification') or 'Not applicable'}"
            ),
            (
                "Error report: "
                f"{error_report_display}"
            ),
            (
                "Error-file rows: "
                f"{error_row_count_display}"
            ),
        ]
        if result.get("failure_reason"):
            detail_lines.extend(
                [
                    f"Failure reason: {result['failure_reason']}",
                    (
                        "Exact matching ZIP found: "
                        + (
                            "Yes"
                            if result.get("matching_zip_found")
                            else "No"
                        )
                    ),
                ]
            )
        detail_lines.append(f"Detail: {result['detail']}")
        escaped_details = "<br>".join(
            html.escape(str(detail_line))
            for detail_line in detail_lines
        )
        result_sections.append(
            '<div style="margin: 0 0 12pt 0;">'
            f"<strong>{heading}</strong><br>"
            f"{escaped_details}"
            "</div>"
        )

    return "".join(result_sections)


def build_summary_email_body(
    finished_at: datetime,
    results: list[dict],
    overall_result: str,
    attachment_paths: list[Path],
    project_error: Exception | None = None,
) -> str:
    processed_count = sum(
        result["status"].startswith("PROCESSED")
        for result in results
    )
    skipped_count = sum(
        result["status"] == "SKIPPED"
        for result in results
    )
    processing_error_count = sum(
        result["status"] == "PROCESSED WITH ERRORS"
        for result in results
    )
    failed_count = sum(
        result["status"] == "FAILED"
        for result in results
    )

    summary_lines = [
        f"Overall result: {overall_result}",
        f"Files processed: {processed_count}",
        f"Files skipped: {skipped_count}",
        (
            "Files reporting processing errors: "
            f"{processing_error_count}"
        ),
        f"Files failed: {failed_count}",
        f"ZIP files attached: {len(attachment_paths)}",
    ]
    run_lines = [
        f"Run ID: {RUN_ID}",
        f"Started: {format_datetime(RUN_STARTED_AT)}",
        f"Finished: {format_datetime(finished_at)}",
        (
            "Total duration: "
            f"{format_duration(RUN_STARTED_AT, finished_at)}"
        ),
    ]

    failure_html = ""

    if project_error is not None:
        failure_lines = [
            "Failure details:",
            f"Error type: {type(project_error).__name__}",
            f"Error message: {project_error}",
        ]
        failure_html = (
            '<div style="margin: 0 0 12pt 0;">'
            + "<br>".join(
                html.escape(str(line))
                for line in failure_lines
            )
            + "</div>"
        )

    attachment_message = (
        "All import results ZIP files found during this run are attached."
        if attachment_paths
        else "No import results ZIP was produced during this run."
    )

    return (
        '<div style="font-family: Calibri, Arial, sans-serif; '
        'font-size: 11pt; color: #000000; line-height: 1.35;">'
        '<div style="margin: 0 0 12pt 0;">'
        "PIM TEST DELTA DAILY IMPORT REPORT"
        "</div>"
        '<div style="margin: 0 0 12pt 0;">'
        + "<br>".join(
            html.escape(str(line))
            for line in summary_lines
        )
        + "</div>"
        '<div style="margin: 0 0 12pt 0;">'
        + "<br>".join(
            html.escape(str(line))
            for line in run_lines
        )
        + "</div>"
        + failure_html
        + '<div style="margin: 0 0 6pt 0;">File results:</div>'
        + format_file_results(results)
        + '<div style="margin: 0;">'
        + html.escape(attachment_message)
        + "</div>"
        "</div>"
    )


def make_not_run_result(file_config: dict) -> dict:
    return {
        "file_name": file_config["file_name"],
        "error_file_name": file_config["error_file_name"],
        "source_file": file_config["source_file"],
        "status": "NOT RUN",
        "detail": "Not reached because an earlier file failed.",
    }


def process_delta_file(
    file_config: dict,
    file_state: dict,
) -> dict:
    file_name = file_config["file_name"]
    error_file_name = file_config["error_file_name"]
    source_file = file_config["source_file"]
    modification_info = None

    result = {
        "file_name": file_name,
        "error_file_name": error_file_name,
        "source_file": source_file,
        "status": "FAILED",
        "detail": "File processing did not complete.",
    }

    try:
        modification_info = inspect_source_file_modification(
            file_state,
            source_file,
        )
        result["current_modified"] = modification_info[
            "current_modified"
        ]
        result["previous_modified"] = modification_info[
            "previous_modified"
        ]

        if not modification_info["should_process"]:
            result["status"] = "SKIPPED"
            result["detail"] = (
                "The source file's last-modified timestamp has not "
                "changed. No copy, browser import, or ZIP search was "
                "performed."
            )
            logging.info(
                "%s skipped. Last modified: %s.",
                file_name,
                modification_info["current_modified"],
            )
            return result

        destination_file = copy_delta_file(
            source_file,
            file_name,
        )
        result["destination_file"] = destination_file
        expected_input_size = destination_file.stat().st_size
        expected_input_sha256 = calculate_file_sha256(
            destination_file
        )
        result["input_file_sha256"] = expected_input_sha256
        logging.info(
            "Copied-file SHA-256 for %s: %s",
            file_name,
            expected_input_sha256,
        )

        # Allow a two-second tolerance before starting this file's browser session.
        results_not_before = time.time() - 2
        (
            result["success_screenshot_path"],
            starting_report_call_confirmed_at,
        ) = run_import_catalog_report(file_name)
        result_search_deadline = (
            starting_report_call_confirmed_at
            + ZIP_SEARCH_TIMEOUT_SECONDS
        )

        logging.info(
            "Waiting %s seconds before checking import results for the "
            "result ZIP for %s. This wait is included in the %s-minute "
            "result-verification deadline.",
            INITIAL_RESULTS_WAIT_SECONDS,
            file_name,
            ZIP_SEARCH_TIMEOUT_SECONDS // 60,
        )
        time.sleep(INITIAL_RESULTS_WAIT_SECONDS)

        (
            result_zip_path,
            zip_input_member_name,
            error_member_name,
            error_file_bytes,
        ) = find_recent_result_zip(
            results_not_before,
            file_name,
            expected_input_size,
            expected_input_sha256,
            error_file_name,
            result_search_deadline,
        )

        error_row_count = count_error_file_rows(error_file_bytes)
        contains_errors = (
            error_row_count != EXPECTED_ERROR_FREE_ROW_COUNT
        )

        result["result_zip_path"] = result_zip_path
        result["zip_integrity_verification"] = "Passed"
        result["zip_input_member_name"] = zip_input_member_name
        result["zip_input_verification"] = (
            f"{zip_input_member_name} (exact content match)"
        )
        result["error_member_name"] = error_member_name
        result["error_row_count"] = error_row_count
        result["error_report_was_produced"] = True
        result["contains_errors"] = contains_errors
        result["status"] = (
            "PROCESSED WITH ERRORS"
            if contains_errors
            else "PROCESSED WITHOUT ERRORS"
        )
        result["detail"] = (
            "The file was processed and its error report indicates "
            "processing errors."
            if contains_errors
            else "The file was processed without detected errors."
        )

        mark_source_file_as_processed(
            state=file_state,
            source_file=source_file,
            modification_info=modification_info,
            result_zip_path=result_zip_path,
            zip_input_member_name=zip_input_member_name,
            input_file_sha256=expected_input_sha256,
            error_member_name=error_member_name,
            error_row_count=error_row_count,
            contains_errors=contains_errors,
        )
        return result

    except Exception as error:
        if isinstance(error, ErrorReportNotGeneratedError):
            result["failure_reason"] = "ERROR REPORT NOT GENERATED"
            result["expected_error_file_name"] = error.error_file_name
            result["matching_zip_found"] = (
                error.matching_zip_path is not None
            )
            if error.matching_zip_path is not None:
                result["result_zip_path"] = error.matching_zip_path
                result["zip_integrity_verification"] = "Passed"
                result["zip_input_verification"] = (
                    f"{file_name} (exact content match)"
                )

        result["exception"] = error
        result["detail"] = (
            f"{type(error).__name__}: {error}"
        )
        logging.exception("%s processing failed.", file_name)
        return result


# ============================================================
# Main workflow
# ============================================================

def main() -> None:
    results = []
    project_error = None

    logging.info(
        "%s started. Run ID: %s",
        PROCESS_NAME,
        RUN_ID,
    )

    try:
        validate_configuration()
        file_state = load_file_state()

        for index, file_config in enumerate(FILE_CONFIGS):
            result = process_delta_file(file_config, file_state)
            results.append(result)

            if result["status"] == "FAILED":
                project_error = result.get("exception") or RuntimeError(
                    f"{result['file_name']} failed."
                )
                raise project_error

            if (
                index < len(FILE_CONFIGS) - 1
                and result["status"].startswith("PROCESSED")
            ):
                logging.info(
                    "Waiting %s seconds before the next file.",
                    BETWEEN_FILE_WAIT_SECONDS,
                )
                time.sleep(BETWEEN_FILE_WAIT_SECONDS)

        finished_at = datetime.now()
        attachment_paths = get_email_attachments(results)
        contains_errors = any(
            result["status"] == "PROCESSED WITH ERRORS"
            for result in results
        )
        overall_result = (
            "COMPLETED SUCCESSFULLY - PROCESSING ERRORS FOUND"
            if contains_errors
            else "COMPLETED SUCCESSFULLY"
        )
        email_subject_prefix = (
            "FAILED"
            if contains_errors
            else "SUCCESS"
        )
        email_subject = (
            f"{email_subject_prefix} - {EMAIL_SUBJECT_NAME} - "
            f"{RUN_STARTED_AT.strftime('%Y-%m-%d')}"
        )
        email_body = build_summary_email_body(
            finished_at=finished_at,
            results=results,
            overall_result=overall_result,
            attachment_paths=attachment_paths,
        )

        send_outlook_email(
            recipients=COMPLETED_RUN_EMAIL_RECIPIENTS,
            subject=email_subject,
            body=email_body,
            attachment_paths=attachment_paths,
        )

        logging.info("%s completed.", PROCESS_NAME)
        print()
        print("PIM Test Delta daily import completed.")
        for result in results:
            print(f"{result['file_name']}: {result['status']}")

    except Exception as error:
        project_error = project_error or error
        finished_at = datetime.now()
        logging.exception("%s failed.", PROCESS_NAME)

        completed_file_names = {
            result["file_name"]
            for result in results
        }
        results.extend(
            make_not_run_result(file_config)
            for file_config in FILE_CONFIGS
            if file_config["file_name"] not in completed_file_names
        )

        attachment_paths = get_email_attachments(results)

        automation_failure_subject = (
            f"AUTOMATION FAILED - {EMAIL_SUBJECT_NAME} - "
            f"{RUN_STARTED_AT.strftime('%Y-%m-%d')}"
        )
        automation_failure_body = build_summary_email_body(
            finished_at=finished_at,
            results=results,
            overall_result="FAILED",
            attachment_paths=attachment_paths,
            project_error=project_error,
        )

        try:
            send_outlook_email(
                recipients=AUTOMATION_FAILURE_EMAIL_RECIPIENTS,
                subject=automation_failure_subject,
                body=automation_failure_body,
                attachment_paths=attachment_paths,
            )
        except Exception:
            logging.exception("Could not send failure email.")

        print()
        print("PIM Test Delta daily import failed.")
        print(f"Error type: {type(project_error).__name__}")
        print(f"Error message: {project_error}")
        raise


if __name__ == "__main__":
    main()
