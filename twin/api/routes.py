import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from twin.api.auth import require_owner
from twin.db import get_session
from twin.models import ModelRoute

router = APIRouter(prefix="/api/routes", tags=["routes"], dependencies=[Depends(require_owner)])


class RouteUpdate(BaseModel):
    primary_model: str
    fallback_models: List[str] = Field(default_factory=list)
    params: Dict[str, Any] = Field(default_factory=dict)


def serialize(route: ModelRoute) -> Dict[str, Any]:
    return {
        "task_type": route.task_type,
        "primary_model": route.primary_model,
        "fallback_models": json.loads(route.fallback_models or "[]"),
        "params": json.loads(route.params_json or "{}"),
        "updated_at": route.updated_at.isoformat(),
    }


def get_route(session: Session, task_type: str) -> Optional[ModelRoute]:
    return session.execute(
        select(ModelRoute).where(ModelRoute.task_type == task_type)
    ).scalar_one_or_none()


@router.get("")
def list_routes(session: Session = Depends(get_session)):
    routes = session.execute(select(ModelRoute)).scalars().all()
    return [serialize(route) for route in routes]


@router.put("/{task_type}", dependencies=[Depends(require_owner)])
def upsert_route(
    task_type: str, body: RouteUpdate, session: Session = Depends(get_session)
):
    route = get_route(session, task_type)
    if route is None:
        route = ModelRoute(task_type=task_type)
        session.add(route)
    route.primary_model = body.primary_model
    route.fallback_models = json.dumps(body.fallback_models, ensure_ascii=False)
    route.params_json = json.dumps(body.params, ensure_ascii=False)
    session.commit()
    session.refresh(route)
    return serialize(route)


@router.get("/{task_type}")
def read_route(task_type: str, session: Session = Depends(get_session)):
    route = get_route(session, task_type)
    if route is None:
        raise HTTPException(status_code=404, detail="route not found")
    return serialize(route)
