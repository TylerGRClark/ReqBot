"""The public checklist interface (docs/plans/PUBLIC_CHECKLIST_PLAN.md, section 3): a calling server posts a PDF, gets a ticket, polls, and downloads the Excel checklist once.

Nothing is kept: the PDF, the working files and the record are deleted when the workbook is downloaded or after `REQBOT_CHECKLIST_RESULT_SECONDS`. Every call needs a service key
(`reqbot service-key add`), which identifies the calling **server**; a ticket works only with the key that made it, and an unknown ticket, another key's ticket and an expired one
all look the same (404). The file's name is not kept, and the answers never include internal addresses or error text.
"""
import logging
import os
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from api.deps import require_service_key
from core import config as _config
from core import scratch, service_keys
from services import intake_service, job_service
from services.intake_service import IntakeError
from services.job_service import JobAlreadyQueued, JobQueueFull

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/checklists")
ENV_SWITCH = "REQBOT_PUBLIC_CHECKLISTS"
ENV_MAX_PAGES = "REQBOT_CHECKLIST_MAX_PAGES"
DEFAULT_MAX_PAGES = 100
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
NO_STORE = {"Cache-Control": "no-store"}


def max_pages() -> int:
    try:
        value = int(os.environ.get(ENV_MAX_PAGES, ""))
    except ValueError:
        return DEFAULT_MAX_PAGES
    return value if value > 0 else DEFAULT_MAX_PAGES


# What a caller is told about a refused upload. The intake messages can carry server details (a folder path from the container wall, the reader's own words), so only the two that
# are built from numbers alone pass through; the rest are fixed sentences and the detail stays in the server's log.
_PUBLIC_MESSAGES = {
    "not_pdf": "The file is not a PDF.",
    "bad_name": "The file is not a PDF.",
    "unreadable": "The file could not be read as a PDF.",
    "wall_down": "The service cannot read files right now. Please try again later.",
}


def _public_message(e: IntakeError) -> str:
    if e.code in ("too_large", "too_many_pages"):
        return e.message
    return _PUBLIC_MESSAGES.get(e.code, "The file could not be accepted.")


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message}, headers=NO_STORE)


def _on() -> None:
    if os.environ.get(ENV_SWITCH, "").strip().lower() in ("0", "false", "no", "off"):
        raise _error(503, "switched_off", "The checklist service is switched off.")


@router.post("", status_code=202)
async def submit(request: Request, key: str = Depends(require_service_key)) -> Response:
    """Take a PDF as the raw request body and queue its checklist. 202 with {ticket, status_url}. The optional `X-Submitter` header names the end user on the caller's side (it is
    kept only as a short digest, to allow one waiting checklist per person)."""
    _on()
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > intake_service.max_upload_bytes():
        raise _error(413, "too_large", f"The file is larger than the {intake_service.max_upload_bytes() // (1024 * 1024)} MB limit.")
    submitter = (request.headers.get("x-submitter") or "").strip()[:200]
    callback_url, callback_ref = "", (request.headers.get("x-callback-ref") or "").strip()[:100]
    asked = (request.headers.get("x-callback-url") or "").strip()
    if asked:
        if not service_keys.callback_hosts(key):
            raise _error(400, "callbacks_not_allowed", "Callbacks are not enabled for this key.")
        callback_url = service_keys.check_callback_url(key, asked) or ""
        if not callback_url:
            raise _error(400, "bad_callback", "The callback address must be an https address on a host listed for this key.")
    processed_dir = _config.load().processed_dir_path()
    folder = scratch.make_job_dir(scratch.root(processed_dir))
    writer = intake_service.UploadWriter(processed_dir, "upload.pdf", into=folder, max_page_count=max_pages())
    ticket = secrets.token_urlsafe(24)
    try:
        async for chunk in request.stream():
            writer.write(chunk)
        meta = await run_in_threadpool(writer.finish)
        job = await run_in_threadpool(lambda: job_service.enqueue_checklist(folder, submitter=submitter, requested_by=f"key:{key}", ticket=ticket, key_name=key, callback_url=callback_url,
                                                                            callback_ref=callback_ref, pages=meta["pages"]))
    except IntakeError as e:
        writer.abort()
        scratch.wipe(folder)
        log.warning("checklist upload refused: %s (%s)", e.code, e.message)   # the detail stays here; the caller gets a fixed sentence
        raise _error(e.status, e.code, _public_message(e)) from None
    except JobQueueFull:
        scratch.wipe(folder)
        raise _error(429, "queue_full", "Too many checklists are waiting. Please try again in a few minutes.") from None
    except JobAlreadyQueued:
        scratch.wipe(folder)
        raise _error(429, "already_active", "A checklist from this submitter is already waiting or running.") from None
    except BaseException:
        writer.abort()
        scratch.wipe(folder)
        raise
    del job  # the job id is not the ticket: it is guessable, the ticket is not
    return Response(status_code=202, media_type="application/json", headers=NO_STORE,
                    content=f'{{"ticket": "{ticket}", "status_url": "/api/v1/checklists/{ticket}"}}')


def _own(ticket: str, key: str) -> dict:
    job = job_service.find_checklist(ticket, key)
    if job is None:
        raise _error(404, "not_found", "No such checklist.")
    return job


@router.get("/{ticket}")
def status(ticket: str, key: str = Depends(require_service_key)) -> Response:
    """{state, ...}: queued (position, estimate_seconds), running (step, percent, estimate_seconds_left), ready (expires_at), failed or expired (reason)."""
    _on()
    import json
    return Response(media_type="application/json", headers=NO_STORE, content=json.dumps(job_service.checklist_status(_own(ticket, key), store=job_service.default_store())))


@router.get("/{ticket}/result")
def result(ticket: str, key: str = Depends(require_service_key)) -> Response:
    """The Excel checklist, once. It and everything else about the job are deleted as it is sent; a second request gets 404."""
    _on()
    job = _own(ticket, key)
    data = job_service.take_checklist_result(job["id"])
    if data is None:
        raise _error(404, "not_found", "No such checklist.")
    return Response(content=data, media_type=XLSX, headers={**NO_STORE, "Content-Disposition": 'attachment; filename="checklist.xlsx"'})
