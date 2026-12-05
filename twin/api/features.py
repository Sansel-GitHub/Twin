import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.exc import IntegrityError

from twin.api.tools import ToolRun, http_tool_error, require_owner, serialize_run
from twin.features import list_features, read_feature, save_feature
from twin.gateway import GatewayError
from twin.tools.registry import ToolError

router = APIRouter(prefix="/api/features", tags=["可配置功能"], dependencies=[Depends(require_owner)])
SLUG = re.compile(r"[a-z][a-z0-9_-]{0,31}")


class FeatureConfig(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    kind: Literal["chat", "embedding", "tool"]
    model_id: str | None = Field(default=None, max_length=200)
    tool_id: str | None = Field(default=None, max_length=90)
    system_prompt: str = Field(default="", max_length=8000)
    enabled: bool = True


class FeatureChat(BaseModel):
    text: str = Field(min_length=1)


class FeatureEmbedding(BaseModel):
    input: str | list[str]


@router.get("")
def get_features(request: Request):
    with request.app.state.tools.session_factory() as session:
        return list_features(session)


@router.put("/{slug}")
async def put_feature(slug: str, request: Request, body: FeatureConfig):
    if not SLUG.fullmatch(slug) or not body.label.strip():
        raise HTTPException(422, detail="请填写名称和接口 ID。ID 以小写英文字母开头，可用数字、下划线和短横线。")
    model_gateway = request.app.state.model_gateway
    tools = request.app.state.tools
    values = body.model_dump()
    values["label"] = body.label.strip()
    if body.kind == "tool":
        if not body.tool_id:
            raise HTTPException(422, detail="请选择已注册的工具。")
        try:
            tool = tools.registry.get(body.tool_id)
            if "workflow" not in tool.callers:
                raise HTTPException(422, detail="该工具尚未授权内部工作流调用。")
        except ToolError as exc:
            raise http_tool_error(exc) from exc
    else:
        values["tool_id"] = None
        if not body.model_id:
            raise HTTPException(422, detail="请选择模型。")
        if model_gateway and await model_gateway.model_capability(body.model_id) != body.kind:
            raise HTTPException(422, detail="请选择与接口类型匹配的已登记模型。")
    if body.kind != "chat":
        values["system_prompt"] = ""

    with tools.session_factory() as session:
        existing = read_feature(session, slug)
        if existing and existing["kind"] != body.kind:
            raise HTTPException(409, detail="这个 ID 已用于另一种接口。请为新接口选一个新 ID。")
        try:
            return save_feature(session, slug, values)
        except IntegrityError as exc:
            session.rollback()
            raise HTTPException(409, detail="接口刚被其他操作修改，请刷新后重试。") from exc


@router.post("/{slug}/run")
async def run_feature(slug: str, request: Request, body: dict):
    tools = request.app.state.tools
    gateway = request.app.state.gateway
    with tools.session_factory() as session:
        feature = read_feature(session, slug)
    if feature is None:
        raise HTTPException(404, detail="没有这个功能接口。")
    if not feature["enabled"]:
        raise HTTPException(409, detail="这个功能接口已停用。")
    model = feature["model_id"]
    try:
        if feature["kind"] == "tool":
            payload = ToolRun.model_validate(body)
            with tools.session_factory() as session:
                task = tools.submit(session, feature["tool_id"], payload.input, payload.files, caller="workflow")
                return JSONResponse(status_code=202, content=serialize_run(task))
        if feature["kind"] == "embedding":
            texts = FeatureEmbedding.model_validate(body).input
            return {"model": model, "embeddings": await gateway.embed(model, texts)}
        text = FeatureChat.model_validate(body).text
        messages = feature_messages(feature, text)
        params = {key: value for key, value in feature["params"].items() if key not in {"model", "messages", "stream"}}
        return await gateway.chat(model, messages, **params)
    except ValidationError as exc:
        raise HTTPException(422, detail="输入格式不匹配。聊天填 text，向量化填 input，工具填 input 和需要的 files。") from exc
    except ToolError as exc:
        raise http_tool_error(exc) from exc
    except GatewayError as exc:
        raise HTTPException(exc.status, detail=str(exc)) from exc


def feature_messages(feature: dict, text: str) -> list[dict]:
    messages = [{"role": "user", "content": text}]
    if feature["system_prompt"].strip():
        messages.insert(0, {"role": "system", "content": feature["system_prompt"]})
    return messages
