import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from twin.models import GatewayFeature, ModelRoute

DEFAULT_FEATURES = {
    "embedding": ("向量化", "embedding", "local_embed"),
    "clean": ("清洗", "chat", "local_chat"),
    "tag": ("打标", "chat", "local_chat"),
    "create": ("创作", "chat", "cloud_chat"),
    "strategize": ("参谋", "chat", "cloud_chat"),
    "maintain": ("维护", "chat", "cloud_chat"),
}


def describe(slug: str, feature: GatewayFeature | None, route: ModelRoute | None) -> dict:
    label, kind, _ = DEFAULT_FEATURES.get(slug, (slug, "chat", None))
    return {
        "slug": slug,
        "label": feature.label if feature else label,
        "kind": feature.kind if feature else kind,
        "enabled": feature.enabled if feature else True,
        "system_prompt": feature.system_prompt if feature else "",
        "tool_id": feature.tool_id if feature else None,
        "model_id": route.primary_model if route else None,
        "params": json.loads(route.params_json or "{}") if route else {},
        "path": f"/api/features/{slug}/run",
    }


def read_feature(session: Session, slug: str) -> dict | None:
    feature = session.get(GatewayFeature, slug)
    route = session.scalar(select(ModelRoute).where(ModelRoute.task_type == slug))
    return describe(slug, feature, route) if feature or route else None


def list_features(session: Session) -> list[dict]:
    items = {item.slug: item for item in session.scalars(select(GatewayFeature))}
    routes = {item.task_type: item for item in session.scalars(select(ModelRoute).order_by(ModelRoute.id))}
    return [describe(key, items.get(key), routes.get(key)) for key in dict.fromkeys((*routes, *items))]


def save_feature(session: Session, slug: str, values: dict) -> dict:
    entry = session.get(GatewayFeature, slug)
    if entry is None:
        entry = GatewayFeature(slug=slug)
        session.add(entry)
    for key in ("label", "kind", "tool_id", "system_prompt", "enabled"):
        setattr(entry, key, values[key])

    route = None
    if entry.kind != "tool":
        route = session.scalar(select(ModelRoute).where(ModelRoute.task_type == slug))
        if route is None:
            route = ModelRoute(task_type=slug)
            session.add(route)
        route.primary_model = values["model_id"]
    session.commit()
    return describe(slug, entry, route)
