import tempfile
from copy import deepcopy
from pathlib import Path
from threading import Event, Lock
from uuid import uuid4

from fastapi import HTTPException

from app.projects import archive
from app.projects.pages import records, reset
from . import review
from .preview import PagePreview
from .journal import Journal, fingerprint, install, now
from .schema import check, local_path
from .workspace import Workspace


class Service:
    def __init__(self, root, ui):
        self.root = root.resolve()
        self.ui = ui
        self.busy = Lock()
        self.cancel = Event()
        self.closing = False
        self.inflight = 0
        self.step = {}
        self.processing_draft = False
        self.jobs = {}
        self.logs = {}
        self.journal = self.new_log()
        self.batch = None
        # The HTTP worker can use any journal. Only the attached book owns the canvas.
        self.foreground = None
        self.bookmarks = {}
        self.order = []
        self.displayed = None
        self.reload_target = None
        for path in self.root.glob("pending-*.mi18n"):
            log = self.new_log(path)
            b = log.pending()
            if b:
                self.jobs[b["id"]] = self.logs[b["id"]] = log
                self.journal, self.batch = log, b
                self.foreground = Path(b["path"])
        if self.foreground:
            self.reload_target = self.foreground

    def new_log(self, path=None):
        return Journal(self.root, self.ui.counts_changed.emit, path)

    def log_for(self, bid, route=""):
        if route.rstrip("/") == "/v1/begin" and not bid:
            return self.new_log()
        return self.logs.get(bid, self.journal)

    def use(self, log):
        self.journal, self.batch = log, log.pending()

    def book_jobs(self, path):
        return [j for j in list(self.jobs.values()) if j.active and Path(j.active["path"]) == path]

    def locks(self, path):
        return {pid: log for log in self.book_jobs(path)
                for pid in log.active["locked"]}

    def check_scope(self, ids):
        check(set(ids) <= set(self.batch["locked"]), "Page outside this batch or already reviewed")

    def project(self, raw):
        path = local_path(raw, {".mi18n"}, self.journal.root)
        check(not path.exists() or archive.native(path), "Expected a native .mi18n project", 422)
        return path

    def workspace(self, path):
        work = Workspace(path, self.ui.call, self.progress)
        if path == self.journal.draft:
            # Include the in-flight call in the same atomic write as its edits.
            work.state._mi18n_audit = self.journal.data
        return work

    def progress(self, index, total, action):
        check(not self.cancel.is_set(), "Cancelled. Changes from this request discarded")
        self.step = dict(index=index, total=total, step=action)
        if self.batch and self.foreground == Path(self.batch["path"]):
            self.ui.progress(self.step)

    def owner(self, actor, batch_id):
        b = self.batch
        check(b and actor == b["actor"] and batch_id == b["id"], "Wrong conversation or batch", 403)
        return b

    def summary(self):
        b = self.batch
        if not b:
            return dict(state="idle")
        return dict(batch_id=b["id"], actor=b["actor"], path=b["path"], state=b["state"],
                    exports=[f["path"] for f in b["exports"]], progress=self.step,
                    summary=b["summary"], locked_page_ids=b["locked"], focus=b["focus"])

    def inspect(self, path):
        if not path.exists():
            return dict(exists=False, processed=False, requires_approval=False, page_count=0)
        with self.workspace(path) as w:
            w.load()
            return dict(exists=True, **w.status())

    def create(self, data):
        path = self.project(data.path)
        check(not path.exists(), "Project already exists")
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            candidate = Path(tmp)/"import.mi18n"
            with self.workspace(candidate) as w:
                if any(Path(raw).suffix.lower() == ".ctpr" for raw in data.inputs):
                    from .ctpr_import import convert_ctpr
                    check(len(data.inputs) == 1, "Import one .ctpr at a time", 422)
                    original = local_path(data.inputs[0], {".ctpr"}, self.journal.root)
                    convert_ctpr(original, candidate, archive.ledger(None))
                    if w.load():
                        w.save()
                else:
                    w.create(data, self.journal.root)
                    w.save()
                result = w.status()
            try:
                install(candidate, path, None)
            except FileExistsError:
                check(False, "Project already exists")
        return dict(created=True, path=str(path), **result)


    def apply(self, w, action, data):
        result = {}
        if action in ("blocks", "translations"):
            nums, result["ids"] = w.edit(data, action == "translations")
        elif action == "brush":
            nums = [data.page]
            w.brush(data)
        elif action == "patch":
            nums = [data.page]
            result = w.patch(data)
        elif action == "render":
            nums = w.numbers(data.pages)
            w.render(nums, data.style)
        elif action == "replace":
            nums = w.numbers(data.pages)
            result["matches"] = 0
            field = "text" if data.field == "source_text" else "translation"
            for n in nums:
                for block in w.page(n)["blk_list"]:
                    old = getattr(block, field)
                    result["matches"] += old.count(data.find)
                    setattr(block, field, old.replace(data.find, data.replacement))
            if field == "translation":
                w.render(nums)
        else:
            nums = w.process(action, data)
        return nums, result

    def revert(self, path, pid, batch_id=None, actor=None, whole=False):
        check(path.is_file(), "Project not found", 404)
        expected = fingerprint(path)
        history = review.history(path)
        item = history.get(pid)
        check(item and (not batch_id or item["batch_id"] == batch_id), "No matching page checkpoint")
        batch_id = item["batch_id"]
        batch = next((r for r in archive.ledger(path)["batches"] if r["id"] == batch_id), None)
        check(batch, "Unknown checkpoint")
        if actor:
            check(batch["actor"] == actor, "Different conversation", 403)
        ids = [pid]
        if whole:
            check(batch["state"] == "approved", "请先完成本批审核")
            ids += [key for key, ops in batch["decisions"].items()
                    if key != pid and any(op["decision"] == "accept" for op in ops)]
        check(all(history.get(key, {}).get("batch_id") == batch_id for key in ids),
              "部分页面已有新修改或已撤回，无法完整撤回")
        check(not self.locks(path).keys() & set(ids), "Page is locked")
        structural = any(history[key]["structure"] for key in ids)
        if structural:
            check(not any(j.active.get("structure") for j in self.book_jobs(path)), "Another layout under review")
        current = self.ui.current()
        visible = current and Path(current).resolve() == path
        if visible:
            self.ui.ensure_saved()
        order = review.read(path)[0]["original_image_files"]
        pages = [str(order.index(key)+1) if key in order else "已删除页" for key in ids]
        check(self.ui.confirm_undo(path, pages, whole, batch), "用户已取消撤回")
        if visible:
            self.ui.ensure_saved()
        if self.foreground == path and self.ui.free and structural:
            self.ui.resume()
        focus = review.revert(path, batch_id, ids, expected)
        self.sync_versions(path)
        if visible:
            if self.foreground == path and not self.ui.free:
                self.reload_target = path
                self.use(self.book_jobs(path)[0])
                self.preview()
            else:
                self.ui.reload_page(path, focus)
        return dict(state="undone", batch_id=batch_id, page_ids=ids)

    def begin(self, data, actor, log=None):
        path = self.project(data.path)
        check(path.is_file() and archive.version(path), "Create the project with /v1/import first", 404)
        siblings = self.book_jobs(path)
        info = self.inspect(path)
        order = info["page_ids"]
        ids = data.page_ids
        check(len(set(ids)) == len(ids), "Duplicate page IDs", 422)
        check(self.foreground != path or self.ui.manual_id not in ids, "Page currently open for manual edits")
        check(not set(ids).intersection(self.locks(path)), "Page is locked")
        check(set(ids) <= set(order), "Unknown page ID")
        log = log or self.new_log()
        b = dict(id=uuid4().hex, actor=actor, path=str(path), state="active",
                 locked=list(ids), focus=ids[0], exports=[], decisions={}, summary="", expected=fingerprint(path))
        attach = self.foreground is None and not siblings
        if attach:
            self.ui.lock()
            self.foreground = path
        try:
            log.prepare(b, path)
            self.logs[b["id"]] = self.jobs[b["id"]] = log
            self.use(log)
            return self.summary() | info
        except Exception:
            if attach:
                self.foreground = None
                self.ui.unlock(None)
            raise

    def request(self, action, data, actor, bid, log=None, op_id=None):
        check(not self.closing, "Shutting down", 503)
        if action == "progress":
            job = self.jobs.get(bid) if bid else next((j for j in self.jobs.values()
                                                       if j.active["actor"] == actor), None)
            if not job or job.active["actor"] != actor:
                return dict(state="idle")
            b = job.active
            return dict(batch_id=b["id"], actor=actor, state=b["state"], path=b["path"],
                        locked_page_ids=b["locked"], progress=self.step if job is self.journal else {})
        if action == "cancel":
            self.owner(actor, bid)
            check(self.step, "No running operation")
            self.cancel.set()
            return dict(cancelling=True)
        check(self.busy.acquire(False), "Busy. Check progress and retry")
        self.cancel.clear()
        refresh = False
        try:
            if action == "import":
                return self.create(data)
            if action in ("begin", "undo"):
                check(bid is None, "Omit X-Batch-Id", 422)
                if action == "undo":
                    return self.revert(self.project(data.path), data.page_id, data.batch_id, actor)
                response = self.begin(data, actor, log)
                refresh = True
                return response
            if action == "status" and not bid:
                raw = data.path or self.ui.current()
                check(raw, "No open project", 404)
                path = self.project(raw)
                last = self.journal.latest(path)
                locked = list(self.locks(path))
                undo = review.history(path) if path.exists() else {}
                return dict(path=str(path), latest_batch=last["id"] if last else None,
                            latest_state=last["state"] if last else None, locked=bool(locked),
                            locked_page_ids=locked, undo_by_page={k:v["batch_id"] for k,v in undo.items()},
                            **self.inspect(path))
            check(bid in self.jobs, "Unknown batch", 403)
            self.use(self.jobs[bid])
            b = self.owner(actor, bid)
            draft = self.journal.draft
            self.processing_draft = True
            if action == "status":
                check(not data.path or self.project(data.path) == Path(b["path"]), "Wrong path")
                return self.summary() | self.inspect(draft)
            check(b["state"] == "active", "Batch is under desktop review")
            if action == "end":
                final = self.end(b, data.summary, op_id)
                if final:
                    return final
                refresh = True
                return self.summary()
            with self.workspace(draft) as w:
                w.load()
                if action in ("pages", "manuscript", "preview"):
                    nums = w.numbers(data.pages)
                    self.check_scope([w.page(n)["page_id"] for n in nums])
                    if action == "manuscript":
                        return dict(pages=[dict(page=n, page_id=w.page(n)["page_id"],
                            source=w.page(n).get("source_lang"), target=w.page(n).get("target_lang"),
                            blocks=[dict(id=x.dsh_id, source_text=x.text, translation=x.translation)
                                    for x in w.page(n)["blk_list"] if (not data.missing or not x.translation)
                                    and (not data.find or data.find in x.text or data.find in x.translation)])
                            for n in nums if not w.page(n).get("skip")])
                    if action == "preview":
                        from io import BytesIO
                        from PIL import Image
                        image = Image.fromarray(w.original(nums[0]) if data.original else w.composite(nums[0], data.guides))
                        image.thumbnail((data.size, data.size))
                        buf = BytesIO()
                        image.save(buf, format="JPEG", quality=90)
                        return buf.getvalue()
                    return dict(pages=[w.info(n, True) for n in nums])
                response = self.change(w, action, data, b, op_id or uuid4().hex)
                refresh = True
                return response
        finally:
            self.processing_draft = False
            self.step = {}
            if (refresh and self.batch and not self.ui.free
                    and Path(self.batch["path"]) == self.foreground):
                try:
                    self.preview()
                except Exception as exc:
                    self.ui.error(f"Preview: {exc}")
            self.busy.release()

    def end(self, b, summary, op_id=None):
        journal = self.journal
        steps = review.checkpoints(journal.draft)
        if not steps and b["exports"]:
            target = Path(b["path"])
            attached = self.foreground == target
            if attached and self.ui.free:
                self.ui.resume()
                b = journal.pending()
            # There is no page revision to review. Close the log before releasing locks.
            with archive.LOCK:
                previous = deepcopy(journal.data)
                try:
                    if op_id:
                        op = next(o for o in journal.data["operations"] if o["id"] == op_id)
                        journal.finish(op, b["id"], 200, {"summary": summary})
                    b.update(state="exported", summary=summary, locked=[])
                    ledger = review.merge_log(journal, b, target, True)
                    archive.rewrite(target, source=target, audit=ledger, expected=b["expected"])
                except Exception:
                    journal.data, journal.active = previous, previous["pending"]
                    raise
                journal._complete(target, b)
                self.jobs.pop(b["id"])
            self.sync_versions(target)
            self.batch = None
            if attached:
                self.finish(None)
            return dict(state="exported", batch_id=b["id"], exports=[e["path"] for e in b["exports"]],
                        locked_page_ids=[], summary=summary)
        if not steps:
            # A read-only visit still has a summary but no project mutation to decide.
            pid = b["focus"]
            row = review.read(self.journal.draft)[1][pid]
            steps[pid] = [dict(action="visit", label="查看页面，未修改内容", decision=None,
                               id=uuid4().hex, row=row)]
        b.update(state="review", summary=summary, locked=list(steps))
        if b["focus"] not in steps:
            b["focus"] = next(iter(steps))
        self.persist(b, steps)

    def persist(self, b, steps, supplemental=None):
        journal = self.journal
        with archive.LOCK:
            journal._update(b)
            archive.rewrite(journal.draft, source=journal.draft, audit=journal.data,
                            review=review.encode(steps), supplemental=supplemental)

    def arrange(self, w, data, b):
        order = w.status()["page_ids"]
        pid, anchor = data.page_id, data.before
        check(not any(j.active.get("structure") for j in self.book_jobs(Path(b["path"]))), "Another layout under review")
        check(anchor is None or anchor in order, "Unknown anchor")
        if data.action == "insert":
            self.check_scope([anchor or order[-1]])
        check(order == review.read(Path(b["path"]))[0]["original_image_files"], "Page order changed")
        if data.action == "insert":
            check(not pid and data.inputs, "Insert requires inputs only", 422)
            from .schema import Import
            w.create(Import(inputs=data.inputs), self.root)
            ids = w.status()["page_ids"][len(order):]
            b["locked"].extend(ids)
            for key in ids:
                review.place(order, key, anchor)
        else:
            check(pid in order and not data.inputs, "Select one existing page", 422)
            self.check_scope([pid])
            ids = [pid]
            if data.action == "move":
                check(pid != anchor, "Cannot move a page before itself", 422)
                review.place(order, pid, anchor)
            else:
                check(not anchor and len(order) > 1, "Cannot remove the last page or use before")
                # Keep the removed original visible for its review.
        by_id = {w.state.image_states[k]["page_id"]: k for k in w.state.image_files}
        w.state.image_files = [by_id[k] for k in order]
        b["structure"] = True
        return [order.index(k)+1 for k in ids]

    def change(self, w, action, data, b, op_id):
        journal = self.journal
        steps = review.checkpoints(journal.draft)
        check(not b.get("structure"), "End the layout batch before editing")
        check(action == "export" or not b["exports"], "Export is final. End the batch")
        result = {}
        body = data.model_dump(exclude_unset=True)
        old_order = w.status()["page_ids"]
        if action == "arrange":
            check(not steps, "Use a separate batch for layout")
            nums = self.arrange(w, data, b)
            action = data.action
        else:
            if action in ("blocks", "translations"):
                nums = w.numbers(list(dict.fromkeys(i.page for i in data.items)))
            elif action in ("brush", "patch"):
                nums = w.numbers([data.page])
            else:
                nums = w.numbers(getattr(data, "pages", None))
            self.check_scope([w.page(n)["page_id"] for n in nums])
            if action == "select":
                check(len(nums) == 1, "Select exactly one page", 422)
                b["focus"] = w.page(nums[0])["page_id"]
                journal.record(b)
                return w.status() | {"current_page": nums[0]}
            if action == "export":
                path = local_path(data.path, {".zip", ".cbz", ".pdf"}, self.root)
                check(not path.exists() and all(Path(f["path"]) != path for f in b["exports"]), "Output exists")
                dest = Path(w.tmp.name)/(uuid4().hex+path.suffix.lower())
                w.package(data, dest)
                check(not self.cancel.is_set(), "Cancelled")
                digest = fingerprint(dest)
                try:
                    install(dest, path, None)
                except FileExistsError:
                    check(False, "Output exists")
                b["exports"].append(dict(path=str(path), hash=digest))
                journal.record(b)
                return dict(path=str(path), exported=True, page_count=len(nums))
            nums, result = self.apply(w, action, data)
        check(not self.cancel.is_set(), "Cancelled")
        w.state.curr_img_idx = nums[0]-1
        b["focus"] = w.page(nums[0])["page_id"]
        ids = result.get("ids", [])
        def capture(snapshot):
            _, rows = records(snapshot)
            for n in nums:
                pid = w.page(n)["page_id"]
                args = deepcopy(body)
                label = ""
                created = []
                if action in ("blocks", "translations"):
                    pairs = [(item, uid) for item, uid in zip(args["items"], ids) if item["page"] == n]
                    created = [uid for item, uid in pairs if not item.get("id")]
                    args["items"] = [dict(item, page=1) for item, _ in pairs]
                    label = f"{len(pairs)} 个文本块 · " + " / ".join(
                        str(i.get("translation") or i.get("source_text") or i.get("box") or
                            ("删除" if i.get("remove") else "样式"))[:90] for i, _ in pairs[:3])
                elif action == "patch":
                    args["page"] = 1
                    label = {"paint":"覆色画笔", "rect":"矩形填充", "erase":"擦除覆色"}[data.mode]
                    if result["color"]:
                        label += " " + result["color"]
                elif action == "brush":
                    args["page"] = 1
                    label = {"clear":"清空笔迹", "paint":"涂抹", "erase":"擦除"}[data.mode]
                elif action in ("move", "insert", "remove"):
                    label = f"{Path(w.key(n)).name} · "
                    if action == "move":
                        label += f"第 {old_order.index(pid)+1} 页 → 第 {n} 页"
                    elif action == "insert":
                        label += f"插入到第 {n} 页"
                    else:
                        label += f"从工程移除第 {n} 页，保留源文件"
                else:
                    if action != "preprocess":
                        args["pages"] = [1]
                    if action == "replace":
                        label = f"{data.find[:80]} → {data.replacement[:80]}"
                    if action == "settings":
                        fields = {"source":"原文", "target":"译文", "skip":"跳过"}
                        label = " · ".join(f"{fields[k]} {v}" for k, v in body.items() if k in fields)
                    if action == "render" and data.style:
                        label = " · ".join(f"{k} {v}" for k, v in body["style"].items())
                step = dict(action=action, id=op_id, body=args, decision=None, label=label,
                            created=created, row=rows[pid], before=body.get("before"))
                if action == "insert":
                    step["insert_order"] = [w.page(i)["page_id"] for i in nums]
                steps.setdefault(pid, []).append(step)
            return review.encode(steps)
        with archive.LOCK:
            previous = deepcopy(journal.data)
            journal._update(b)
            try:
                w.state._save_review = capture
                w.save()
                result.update(w.status())
                if action == "remove":
                    result["proposed_order"] = [i for i in old_order if i != data.page_id]
            except Exception:
                journal.data, journal.active = previous, previous["pending"]
                raise
        return result

    def replay(self, pid, ops, folder):
        """Re-evaluate only this page's undecided suffix after a rejection."""
        from .api import ROUTES
        draft = self.journal.draft
        row = review.read(Path(self.batch["path"]))[1].get(pid)
        path = Path(folder)/(pid+".mi18n")
        for op_index, op in enumerate(ops):
            if op["decision"]:
                if op["decision"] == "accept":
                    row = op["row"]
                continue
            if not path.exists():
                review.isolate(draft, pid, row, path, supplemental=Path(self.batch["path"]))
            with self.workspace(path) as w:
                w.load()
                try:
                    action = op["action"]
                    args = ROUTES[action].model_validate(op["body"])
                    _, result = self.apply(w, action, args)
                    if op["created"]:
                        created = iter(op["created"])
                        for item, uid in zip(args.items, result["ids"]):
                            if not item.id:
                                restored = next(created)
                                page = w.page(1)
                                next(x for x in page["blk_list"] if x.dsh_id == uid).dsh_id = restored
                                for item in page["viewer_state"].get("text_items_state", []):
                                    if item.get("block_id") == uid:
                                        item["block_id"] = restored
                    if action in ("preprocess", "detect"):
                        # Keep generated IDs only for unambiguously re-detected boxes.
                        from app.projects.parsers import ProjectDecoder
                        import msgpack
                        from app.projects.pages import pack
                        previous = msgpack.unpackb(pack(op["row"]), object_hook=ProjectDecoder().decode)
                        matches = {tuple(x.xyxy): x.dsh_id for x in previous["image_state"]["blk_list"]}
                        for block in w.page(1)["blk_list"]:
                            block.dsh_id = matches.pop(tuple(block.xyxy), block.dsh_id)
                    w.state._save_review = lambda raw: review.encode({pid: [
                        step for step in ops[:op_index] if not step["decision"]]})
                    w.save()
                    row = review.read(path)[1][pid]
                    op["row"] = row
                except HTTPException as exc:
                    op.update(decision="reject", label=f"前置修改未通过，无法应用 · {exc.detail}")
        return path if path.exists() else None

    def preview(self, page=None):
        b = self.batch
        if not b:
            return
        target = Path(b["path"])
        if self.foreground != target:
            return
        locks = self.locks(target)
        manifest, rows = review.read(target)
        order = list(manifest["original_image_files"])
        for log in self.book_jobs(target):
            if log.active.get("structure"):
                proposed = review.read(log.draft)[0]["original_image_files"]
                order = [p for p in proposed if p in rows or p in locks]
                order.extend(p for p in rows if p not in order)
        # Resolve a click using the order that was actually shown, before applying any
        # insertion or move that might have arrived while another page was being edited.
        pid = self.order[page-1] if page is not None else b["focus"]
        self.order = order
        if pid not in locks:
            self.displayed = pid
            return self.ui.edit_page(target, pid, order)
        log = locks[pid]
        self.use(log)
        b = self.batch
        b["focus"] = self.displayed = pid
        info = self.summary()
        ops = review.checkpoints(log.draft).get(pid, [])
        info["steps"] = [{k:op[k] for k in ("id","action","label","decision")} for op in ops]
        info["counts"] = list(reversed(log.audit(b["id"])["counts"]))
        info["remaining"] = len(b["locked"])
        _, draft_rows = review.read(log.draft)
        page_preview = PagePreview(log.draft, rows.get(pid), draft_rows[pid], ops, b["state"] != "active")
        def entry(key):
            if key in rows:
                r = rows[key]
            elif key in draft_rows:
                r = draft_rows[key]
            else:
                r = review.read(locks[key].draft)[1][key]
            meta = r["images"][str(r["image_file_ref"])]
            return ("● " if key in locks else "") + meta["name"], meta["hash"]
        entries = [entry(key) for key in order]
        info["page"] = order.index(pid)+1
        self.ui.show_page(info, entries, page_preview, log.draft)

    def sync_versions(self, path):
        expected = fingerprint(path)
        for log in self.jobs.values():
            if Path(log.active["path"]) == path:
                b = log.pending()
                b["expected"] = expected
                log.record(b)

    def human(self, decision, page=None, token=None, selected=None, *, epoch=None):
        """Invoked by Qt only. Reject stale clicks, even if a new batch is already displayed."""
        check(self.busy.acquire(False), "Busy. Retry after this request finishes")
        self.cancel.clear()
        try:
            if epoch is not None and epoch != self.ui.epoch:
                return
            if decision == "save_page":
                check(self.ui.free, "Select an editable page")
                return self.ui.call(self.ui.save_manual)
            if decision in ("reset", "undo", "undo_batch"):
                path = self.project(self.ui.current())
                pid = page
                check(pid not in self.locks(path), "Page is locked")
                if decision != "reset":
                    return self.revert(path, pid, whole=decision == "undo_batch")
                self.ui.ensure_saved()
                manifest, rows = review.read(path)
                check(pid in rows, "Page changed")
                expected = fingerprint(path)
                undo = review.history(path)
                undo.pop(pid, None)
                reset(rows[pid])
                ledger = archive.ledger(path)
                ledger["reviews"].append(dict(batch=None, page_id=pid, decision="reset", at=now()))
                archive.rewrite(path, source=path, state=review.compose(manifest, rows, pid),
                                audit=ledger, undo=review.history_bytes(undo), expected=expected)
                self.sync_versions(path)
                return self.ui.reload_page(path, pid)
            path = self.foreground
            jobs = self.book_jobs(path)
            check(jobs, "No pending batch in this project")
            if decision == "page":
                self.use(self.locks(path).get(self.displayed, jobs[0]))
                if page is not None:
                    check(1 <= page <= len(self.order), "Invalid page")
                if self.ui.free:
                    self.ui.resume()
                return self.preview(page)
            pid = self.displayed
            log = self.locks(path).get(pid)
            check(log, "Select a locked page")
            self.use(log)
            b = self.batch
            b["focus"] = pid
            if decision == "interrupt":
                check(b["state"] == "active", "Batch already ended")
                if self.end(b, "用户中断会话，审核已完成的操作"):
                    return
                return self.preview()
            check(b["state"] == "review", "Wait for end")
            steps = review.checkpoints(log.draft)
            check(token is None or token == (b["id"], pid, review.pending(steps[pid])["id"]), "审核内容已改变")
            check(decision in ("approve", "reject", "page_rest", "approve_all"), "Invalid decision")
            remaining = [op["id"] for op in steps[pid] if not op["decision"]]
            if decision in ("approve", "reject"):
                check(selected and list(selected) == remaining[:len(selected)], "请选择从最早未审操作开始的连续范围")
            if fingerprint(path) != b["expected"]:
                check(decision == "reject", "File changed outside batch")
                log._complete(None, b)
                self.jobs.pop(b["id"])
                self.reload_target = None
                return self.finish(None)
            completed = []
            with tempfile.TemporaryDirectory() as tmp:
                extra = None
                for key in list(b["locked"]) if decision == "approve_all" else [pid]:
                    ops = steps[key]
                    undecided = [op for op in ops if not op["decision"]]
                    affected = undecided[:len(selected)] if decision in ("approve", "reject") else undecided
                    for op in affected:
                        op["decision"] = "reject" if decision == "reject" else "accept"
                    if decision == "reject" and review.pending(ops):
                        extra = self.replay(key, ops, tmp)
                    if not review.pending(ops):
                        completed.append(key)
                    log.data["reviews"].append(dict(batch=b["id"], page_id=key, decision=decision,
                                                    operation=affected[0]["id"],
                                                    operations=[op["id"] for op in affected], at=now()))
                if not completed:
                    self.persist(b, steps, supplemental=extra)
                    return self.preview()
                try:
                    terminal = review.publish(log, b, steps, completed)
                except Exception:
                    log.data = archive.ledger(log.draft)
                    log.active = log.data["pending"]
                    self.use(log)
                    raise
                if terminal:
                    self.jobs.pop(b["id"])
                else:
                    b["focus"] = b["locked"][0]
                    self.persist(b, steps)
                self.sync_versions(path)
                return self.finish(path if b["state"] != "rejected" else None)
        finally:
            self.step = {}
            self.busy.release()

    def finish(self, path):
        if path:
            self.reload_target = path
        jobs = self.book_jobs(self.foreground)
        if jobs:
            self.use(jobs[0])
            return self.preview()
        self.bookmarks.pop(self.foreground, None)
        self.foreground = None
        self.order = []
        self.batch = self.displayed = None
        self.ui.unlock(self.reload_target)
        self.reload_target = None
