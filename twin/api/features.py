import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.exc import IntegrityError

from twin.api.auth import require_owner
from twin.features import list_features, read_feature, save_feature
from twin.gateway import GatewayError

router = APIRouter(prefix="/api/features", tags=["可配置功能"], dependencies=[Depends(require_owner)])
SLUG = re.compile(r"[a-z][a-z0-9_-]{0,31}")


class FeatureConfig(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    kind: Literal["chat", "embedding"]
    model_id: str | None = Field(default=None, max_length=200)
    system_prompt: str = Field(default="", max_length=8000)
    enabled: bool = True


class FeatureChat(BaseModel):
    text: str = Field(min_length=1)


class FeatureEmbedding(BaseModel):
    input: str | list[str]


@router.get("")
def get_features(request: Request):
    with request.app.state.sessions() as session:
        return list_features(session)


@router.put("/{slug}")
async def put_feature(slug: str, request: Request, body: FeatureConfig):
    if not SLUG.fullmatch(slug) or not body.label.strip():
        raise HTTPException(422, detail="请填写名称和接口 ID。ID 以小写英文字母开头，可用数字、下划线和短横线。")
    model_gateway = request.app.state.model_gateway
    values = body.model_dump()
    values["label"] = body.label.strip()
    if not body.model_id:
        raise HTTPException(422, detail="请选择模型。")
    if model_gateway and await model_gateway.model_capability(body.model_id) != body.kind:
        raise HTTPException(422, detail="请选择与接口类型匹配的已登记模型。")
    if body.kind != "chat":
        values["system_prompt"] = ""

    with request.app.state.sessions() as session:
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
    gateway = request.app.state.gateway
    with request.app.state.sessions() as session:
        feature = read_feature(session, slug)
    if feature is None:
        raise HTTPException(404, detail="没有这个功能接口。")
    if not feature["enabled"]:
        raise HTTPException(409, detail="这个功能接口已停用。")
    model = feature["model_id"]
    try:
        if feature["kind"] == "embedding":
            texts = FeatureEmbedding.model_validate(body).input
            return {"model": model, "embeddings": await gateway.embed(model, texts)}
        text = FeatureChat.model_validate(body).text
        messages = feature_messages(feature, text)
        params = {key: value for key, value in feature["params"].items() if key not in {"model", "messages", "stream"}}
        return await gateway.chat(model, messages, **params)
    except ValidationError as exc:
        raise HTTPException(422, detail="输入格式不匹配。聊天填 text，向量化填 input。") from exc
    except GatewayError as exc:
        raise HTTPException(exc.status, detail=str(exc)) from exc


def feature_messages(feature: dict, text: str) -> list[dict]:
    messages = [{"role": "user", "content": text}]
    if feature["system_prompt"].strip():
        messages.insert(0, {"role": "system", "content": feature["system_prompt"]})
    return messages
