"""Only this allow-list is exposed over HTTP. Review controls stay in the Qt process."""
import logging
import re
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import schema as s


ROUTES = {
    "begin": s.Begin, "import": s.Create, "arrange": s.Arrange, "undo": s.Undo,
    "end": s.End, "cancel": s.Input, "select": s.Pages,
    "preprocess": s.Preprocess, "detect": s.Tools, "ocr": s.Tools, "segment": s.Tools,
    "clean": s.Tools, "reset_clean": s.Tools, "settings": s.Tools, "clear_boxes": s.Tools,
    "blocks": s.Edit, "brush": s.Brush, "patch": s.Patch, "translations": s.Manuscript,
    "replace": s.Replace, "render": s.Render, "export": s.Export,
}


def build_api(service):
    app = FastAPI(title="Manga I18n", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def draining(request: Request, call_next):
        if service.closing:
            return JSONResponse({"detail": "Shutting down"}, 503)
        h = request.headers
        if ("origin" in h or "sec-fetch-site" in h or
                h.get("host") not in ("127.0.0.1:18181", "localhost:18181")):
            return JSONResponse({"detail": "Local clients only"}, 403)
        actor = h.get("x-conversation-id", "")
        if not re.fullmatch(s.UUID4_PATTERN, actor):
            return JSONResponse({"detail": "X-Conversation-Id must be UUIDv4, 32 lowercase hex digits"}, 401)
        # A stalled upload must not hold the desktop open. Count only complete requests.
        if request.method == "POST":
            await request.body()
        if service.closing:
            return JSONResponse({"detail": "Shutting down"}, 503)
        service.inflight += 1
        try:
            return await local(request, call_next, actor)
        finally:
            service.inflight -= 1

    async def local(request: Request, call_next, actor):
        bid = request.headers.get("x-batch-id")
        request.state.actor, request.state.batch = actor, bid
        request.state.detail = {}
        request.state.journal = request.state.operation = None
        # Import and desktop-confirmed rollback are outside the operation log.
        if request.method == "POST" and request.url.path.rstrip("/") in ("/v1/import", "/v1/undo"):
            if bid is not None:
                return JSONResponse({"detail": "Omit X-Batch-Id"}, 422)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        journal = service.log_for(bid, request.url.path)
        request.state.journal = journal
        if bid is not None and not re.fullmatch(s.UUID4_PATTERN, bid):
            op = journal.start(actor, None, request.method+" "+request.url.path[:120])
            journal.finish(op, None, 422, {"reason": "Invalid X-Batch-Id"})
            return JSONResponse({"detail": "Invalid X-Batch-Id"}, 422, headers={"X-Operation-Id": op["id"]})
        op = journal.start(actor, bid, request.method+" "+request.url.path[:120])
        request.state.operation = op["id"]
        try:
            response = await call_next(request)
        except Exception:
            logging.exception("DSH operation %s failed", op["id"])
            response = JSONResponse({"detail": f"Operation {op['id']} failed. Check the application log"}, 500)
        await run_in_threadpool(journal.finish, op, request.state.batch, response.status_code, request.state.detail)
        response.headers["X-Operation-Id"] = op["id"]
        response.headers["Cache-Control"] = "no-store"
        return response

    def dispatch(request, action, data):
        state = request.state
        if hasattr(data, "model_dump"):
            args = data.model_dump(exclude_unset=True)
            state.detail = {k: v for k, v in args.items() if k not in ("items", "points", "find", "replacement")}
            if "items" in args:
                state.detail["items"] = len(args["items"])
                state.detail["pages"] = sorted({item["page"] for item in args["items"]})
        else:
            state.detail = vars(data)
        try:
            result = service.request(action, data, state.actor, state.batch, state.journal, state.operation)
        except HTTPException as e:
            state.detail["reason"] = str(e.detail)
            raise
        if action == "begin":
            state.batch = result["batch_id"]
        return result

    def add(action, model):
        def endpoint(request: Request, body: model):
            return dispatch(request, action, body)
        app.post("/v1/"+action, name=action)(endpoint)

    for action, model in ROUTES.items():
        add(action, model)

    @app.get("/v1/options")
    def options():
        return dict(actions=list(ROUTES), source=["Auto", *s.language_codes],
                    target=list(s.language_codes), inputs=sorted(s.IMAGES | s.COMICS | {".ctpr"}),
                    outputs=[".cbz", ".zip", ".pdf"], project=".mi18n",
                    style=s.Style().model_dump(), tools=s.Tools().model_dump(exclude_none=True))

    @app.get("/v1/status")
    def status(request: Request, path: str | None = None):
        return dispatch(request, "status", SimpleNamespace(path=path))

    @app.get("/v1/progress")
    def progress(request: Request):
        return dispatch(request, "progress", SimpleNamespace())

    @app.get("/v1/pages")
    def pages(request: Request, pages: list[int] | None = Query(None)):
        return dispatch(request, "pages", SimpleNamespace(pages=pages))

    @app.get("/v1/manuscript")
    def manuscript(request: Request, pages: list[int] | None = Query(None), missing: bool = False,
                   find: str | None = None):
        return dispatch(request, "manuscript", SimpleNamespace(pages=pages, missing=missing, find=find))

    @app.get("/v1/preview")
    def preview(request: Request, page: int, size: int = Query(960, ge=128, le=2048), guides: bool = False, original: bool = False):
        content = dispatch(request, "preview", SimpleNamespace(pages=[page], size=size, guides=guides, original=original))
        return Response(content, media_type="image/jpeg")

    @app.get("/v1/audit")
    def audit(request: Request, batch_id: s.Identifier | None = None, path: str | None = None,
              offset: int = Query(0, ge=0)):
        request.state.detail = dict(batch_id=batch_id, path=path, offset=offset)
        bid = batch_id or request.state.batch
        journal = service.log_for(bid)
        if not path and not bid:
            path = service.ui.current()
            if not path and service.jobs:
                raise HTTPException(404, "No open project")
        target = service.project(path) if path else None
        if target and not bid:
            jobs = service.book_jobs(target)
            if jobs:
                journal = service.locks(target).get(service.displayed, jobs[0])
        return journal.audit(bid, target, offset)

    return app
