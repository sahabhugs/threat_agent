import os
import time
from base64 import urlsafe_b64encode
from contextlib import closing
from os.path import normcase
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .dialogue import clarification, reply, statistics_reply
from .language import ModelUnavailable, REASON_PREFIX, parse
from .management import management_intent, management_reply
from .storage import ConcurrentTurn, StaleDraft, Store, UnknownConversation
from threat_agent.storage import SQLiteStore


WEB_DIR = Path(__file__).with_name("web")


class ChatInput(BaseModel):
    message: Optional[str] = Field(default=None, max_length=1000)
    page_record_id: Optional[str] = Field(default=None, max_length=128)
    conversation_id: Optional[str] = Field(default=None, max_length=32)
    confirm_draft_id: Optional[str] = Field(default=None, min_length=32, max_length=32)
    selected_record_id: Optional[str] = Field(default=None, max_length=128)


class Confirmation(BaseModel):
    draft_id: str = Field(min_length=32, max_length=32)


def create_app(database, *, interpret_extra=None, summarize=None):
    database_path = Path(database).resolve()
    with closing(SQLiteStore(database_path, role="shadow")):
        pass
    store = Store(database_path, os.environ.get("AGENT_RESULT_TOPIC", "threatResult"))
    cookie_name = "offline_review_" + urlsafe_b64encode(
        normcase(str(database_path)).encode("utf-8")
    ).decode("ascii").rstrip("=")
    app = FastAPI(title="离线评估复核", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")

    def browser_identity(request: Request, response: Response):
        candidate = request.cookies.get(cookie_name)
        owner = store.session(candidate)
        if owner != candidate:
            response.set_cookie(cookie_name, owner, httponly=True, samesite="strict", max_age=30 * 86400)
        response.headers["Cache-Control"] = "no-store"
        return owner

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/v1/review/statistics")
    def statistics(owner=Depends(browser_identity)):
        return store.statistics(owner)

    @app.get("/v1/review/records")
    def records(limit: Optional[int] = Query(None, ge=1, le=200), offset: int = Query(0, ge=0),
                owner=Depends(browser_identity)):
        rows = store.records(limit=limit + 1 if limit else -1, offset=offset)
        result = {"records": [r.source() for r in store.reviewed_records(owner, rows[:limit])]}
        if limit:
            result["has_more"] = len(rows) > limit
        return result

    @app.get("/v1/review/records/{record_id}")
    def detail(record_id: str, owner=Depends(browser_identity)):
        record = next((r for r in store.records([record_id]) if r.record_id == record_id), None)
        if record is None:
            raise HTTPException(404, "没有找到这条评估记录。")
        history = store.annotations(owner, record_id)
        record, = store.reviewed_records(owner, (record,))
        return {
            "record": {**record.source(), "reason": record.reason},
            "annotations": history,
        }

    @app.get("/v1/review/conversations")
    def conversations(owner=Depends(browser_identity)):
        return {"conversations": store.conversations(owner)}

    @app.get("/v1/review/conversations/{conversation_id}")
    def history(conversation_id: str, owner=Depends(browser_identity)):
        try:
            _, revision, state = store.conversation(owner, conversation_id)
        except UnknownConversation as error:
            raise HTTPException(404, "当前浏览器没有这段对话。") from error
        messages = store.messages(owner, conversation_id)
        return {"messages": messages, "page_record_id": state.get("page_record_id"), "pending": state.get("pending"),
                "partial": len(messages) < 2 * (revision + 1)}

    @app.post("/v1/review/chat")
    def chat(body: ChatInput, owner=Depends(browser_identity)):
        message = (body.message or "").strip()
        if bool(message) == bool(body.selected_record_id):
            raise HTTPException(422, "请输入一条消息，或选择一条待复核记录。")
        try:
            conversation_id, revision, state = store.conversation(owner, body.conversation_id)
            command = message.rstrip("。！!")
            binding = state.pop("confirmation", None)
            confirm = command in ("确认复核", "确认提交复核", "确认采纳")
            preview = command in ("将待采纳建议设置为已采纳", "采纳待采纳建议", "核对待采纳建议", "采纳建议")
            cancel = command in ("取消", "取消复核", "取消建议", "取消草稿")
            intent = None if confirm or preview or cancel or REASON_PREFIX.match(message) else management_intent(
                message, state.get("management"), interpret_extra)
            if confirm or preview or cancel or intent:
                if confirm and binding:
                    if binding["page"] != body.page_record_id or (
                            body.confirm_draft_id and body.confirm_draft_id != binding["draft_id"]):
                        raise StaleDraft
                    result = {"kind": "reviewed", "binding": binding}
                elif preview or confirm:
                    key = body.page_record_id or state.get("record_id")
                    result = clarification("没有可确认的复核草稿。请先选中记录并核对复核内容。")
                    if key and not state.get("pending"):
                        row = next((r for r in store.records([key]) if r.record_id == key), None)
                        if row:
                            record, = store.reviewed_records(owner, (row,))
                            if record.pending_adoption:
                                suggestion = next(a for a in store.annotations(owner, key)
                                                  if a["source"] and a["source"]["version"] == record.version)
                                if suggestion["level_format"] == "numeric" and suggestion["reason"].strip():
                                    result = {"kind": "preview", "text": "请核对旧建议，确认后仅在本人离线记录中生效。",
                                              "preview": {**record.source(), "draft_id": suggestion["draft_id"],
                                                          "proposed_level": None if suggestion["inherited_level"] else suggestion["proposed_level"],
                                                          "proposed_score": suggestion["proposed_score"],
                                                          "reason": suggestion["reason"], "original_reason": record.reason}}
                elif cancel:
                    pending = state.pop("pending", None)
                    state.pop("management", None)
                    result = clarification("已取消待完成的复核。" if pending or binding else "当前没有待完成的复核。")
                else:
                    result = management_reply(store, owner, intent, message, summarize)
                    state["management"] = intent
                user = {"kind": "message", "text": body.message, "page_record_id": body.page_record_id,
                        "selected_record_id": None}
                store.save_turn(owner, conversation_id, revision, state, user, result)
                return {"conversation_id": conversation_id, "pending": state.get("pending"), **result}
            state.pop("management", None)
            parsed = parse(message, (*store.record_ids(), *store.target_ids()))
            ids = None
            if parsed.intent not in ("records", "target_ids", "unknown") or parsed.selector_only:
                ids = set(parsed.target_ids)
                if parsed.intent != "statistics" and state.get("record_id"):
                    ids.add(state["record_id"])
                if body.page_record_id:
                    ids.add(body.page_record_id)
                if "pending" in state:
                    pending = state["pending"]
                    ids.update(pending["options"])
                    if pending["record_id"]:
                        ids.add(pending["record_id"])
            records = store.reviewed_records(owner, store.records(ids))
            if body.page_record_id is not None and not any(r.record_id == body.page_record_id for r in records):
                raise HTTPException(404, "当前页面的评估记录不存在。")
            page = next((record for record in records if record.record_id == body.page_record_id), None)
            page_changed = ("page_record_id" in state and
                            body.page_record_id != state["page_record_id"])
            if len(parsed.target_ids) == 1:
                explicit_id = parsed.target_ids[0]
                named_record = next((record for record in records if record.record_id == explicit_id), None)
                target_id = named_record.target_id if named_record else explicit_id
            elif len(parsed.target_ids) > 1:
                target_id = None
            elif parsed.page_reference or (page_changed and page):
                target_id = page.target_id if page else None
            elif parsed.conversation_reference:
                target_id = state.get("target_id") or state.get("record_id")
            else:
                target_id = state.get("target_id") or state.get("record_id") or (page.target_id if page else None)
            context = (store.target_context(target_id, int(time.time() * 1000))
                       if parsed.intent == "unknown" and target_id else None)
            result = reply(state, message, body.page_record_id, body.selected_record_id,
                           records, parsed, interpret_extra, target_context=context)
            if result["kind"] == "statistics":
                result = statistics_reply(store.statistics(owner), summarize)
            elif result["kind"] == "history":
                source = result["source"]
                history = store.annotations(owner, source["record_id"])
                result.update(annotations=history, text=f"{source['target_id']} 的本人复核历史共 {len(history)} 条。")
            user = {"kind": "selection" if body.selected_record_id else "message",
                    "text": body.message if message else f"选择 {body.selected_record_id}",
                    "page_record_id": body.page_record_id, "selected_record_id": body.selected_record_id}
            store.save_turn(owner, conversation_id, revision, state, user, result)
        except UnknownConversation as error:
            raise HTTPException(404, "当前浏览器没有这段对话，请开始新对话。") from error
        except StaleDraft as error:
            raise HTTPException(409, "记录、复核结果或页面已更新，请重新核对。") from error
        except ConcurrentTurn as error:
            raise HTTPException(409, "对话已有新消息，请重试。") from error
        except TimeoutError as error:
            raise HTTPException(504, "本机模型响应超时，请重试。") from error
        except ModelUnavailable as error:
            raise HTTPException(503, "本机模型暂不可用。") from error
        return {"conversation_id": conversation_id, "pending": state.get("pending"), **result}

    @app.post("/v1/review/annotations")
    def confirm(body: Confirmation, owner=Depends(browser_identity)):
        try:
            result = store.confirm(owner, body.draft_id)
        except StaleDraft as error:
            raise HTTPException(409, "记录已更新或草稿格式已过期，请重新核对并生成新草稿。") from error
        if result is None:
            raise HTTPException(404, "当前浏览器没有这条确认草稿。")
        return result

    @app.post("/v1/review/adoptions")
    def adopt(body: Confirmation, owner=Depends(browser_identity)):
        try:
            result = store.adopt(owner, body.draft_id)
        except StaleDraft as error:
            raise HTTPException(409, "记录或建议已经更新，或旧版建议缺少有效来源。请重新核对。") from error
        if result is None:
            raise HTTPException(404, "没有找到本人已保存的建议。")
        return result

    return app
