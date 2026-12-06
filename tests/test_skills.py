import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from twin.gateway import GatewayError
from twin.skills.registry import SkillNotFound, SkillRegistry, SkillUnavailable
from twin.skills.runner import SkillRunner

ROOT = Path(__file__).resolve().parents[1]
AUTH = {"Authorization": "Bearer test-tools-token"}

ANALYSIS = {
    "score": "88分",
    "verdict": "真实经历带来信任",
    "summary": "强在具体数字，弱在结尾没有行动建议。",
    "hook": "我投一万广告只卖一万",
    "strengths": [{"point": "真实经历", "evidence": "投一万广告只卖一万", "traffic": "容易共鸣"}],
    "audience": "中小企业老板",
    "angles": "广告预算怎么花才不冤",
    "risks": "缺少具体数据",
}


class FakeGateway:
    def __init__(self):
        self.calls = []

    async def chat(self, model, messages, **kwargs):
        self.calls.append({"model": model, "messages": messages, **kwargs})
        return {"choices": [{"message": {"content": json.dumps(ANALYSIS, ensure_ascii=False)},
                             "finish_reason": "stop"}]}


def wait_for(client, path, predicate, timeout=12):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(path)
        assert response.status_code == 200
        last = response.json()
        if predicate(last):
            return last
        time.sleep(0.05)
    pytest.fail(f"{path} did not reach expected state: {last}")


@pytest.fixture
def skill_app(settings):
    from twin.main import create_app

    settings.tools_token = "test-tools-token"
    app = create_app(settings)
    app.state.skills.runner.model_gateway = None
    app.state.skills.runner.gateway = FakeGateway()
    return app


def test_content_traffic_is_registered_with_page_fields():
    registry = SkillRegistry(ROOT / "skills")
    skill = registry.get("content.traffic")
    public = skill.public(include_prompts=True)
    assert public["status"] == "ready"
    assert public["version"] == "1.0.0"
    assert public["execution"] == "model"
    assert {"score", "verdict", "summary", "hook", "strengths",
            "audience", "angles", "risks", "model", "char_count"} <= set(public["output_fields"])
    assert "流量操盘手" in public["prompts"]["system"]
    assert "{{text}}" in public["prompts"]["user"]
    assert len(public["prompt_sha256"]) == 64


def test_skill_registry_rejects_bad_packages(tmp_path):
    root = tmp_path / "skills"
    directory = root / "bad.skill"
    directory.mkdir(parents=True)
    (directory / "skill.json").write_text(json.dumps({
        "schema_version": 1, "id": "bad.skill", "version": "1.0.0",
        "name": "Bad", "description": "bad", "output_schema": {"type": "object"},
    }), encoding="utf-8")
    registry = SkillRegistry(root)
    with pytest.raises(SkillUnavailable):
        registry.get("bad.skill")
    listed = registry.list()
    assert listed[0]["status"] == "unavailable"


def test_skill_runner_normalizes_loose_model_json():
    registry = SkillRegistry(ROOT / "skills")
    skill = registry.get("content.traffic")
    gateway = FakeGateway()
    import asyncio

    result = asyncio.run(SkillRunner(gateway, default_model="qwen-test").run(
        skill, "[0.1 - 1.0] 我投一万广告只卖一万。\n[1.0 - 2.0] 广告复制不了信任。\n",
        {"title": "投流复盘"},
    ))
    assert result["score"] == 88
    assert result["hook"] == {"text": "我投一万广告只卖一万", "type": "", "why": ""}
    assert result["angles"] == ["广告预算怎么花才不冤"]
    assert result["risks"] == ["缺少具体数据"]
    assert result["model"] == "qwen-test"
    assert result["char_count"] > 10
    assert gateway.calls[0]["response_format"]["json_schema"]["schema"]["required"] == [
        "score", "verdict", "summary", "hook", "strengths", "audience", "angles", "risks",
    ]


def test_skill_runner_retries_without_response_format():
    registry = SkillRegistry(ROOT / "skills")
    skill = registry.get("content.traffic")

    class NoSchemaGateway(FakeGateway):
        async def chat(self, model, messages, **kwargs):
            self.calls.append(kwargs)
            if "response_format" in kwargs:
                raise GatewayError("upstream does not support response_format", 400)
            return {"choices": [{"message": {"content": json.dumps(ANALYSIS, ensure_ascii=False)}}]}

    gateway = NoSchemaGateway()
    import asyncio

    result = asyncio.run(SkillRunner(gateway, default_model="qwen-test").run(
        skill, "我投一万广告只卖一万。广告复制不了信任。", {},
    ))
    assert result["score"] == 88
    assert len(gateway.calls) == 2
    assert "response_format" not in gateway.calls[1]


def test_skills_api_lists_and_runs(skill_app):
    with TestClient(skill_app, headers=AUTH) as client:
        listed = client.get("/api/skills")
        assert listed.status_code == 200
        assert listed.json()[0]["id"] == "content.traffic"

        detail = client.get("/api/skills/content.traffic")
        assert detail.status_code == 200
        assert "prompts" in detail.json()

        response = client.post("/api/skills/content.traffic/run", json={
            "text": "我投一万广告只卖一万。广告复制不了信任。",
            "input": {"title": "投流复盘"},
        })
        assert response.status_code == 202
        task = response.json()
        assert task["skill_id"] == "content.traffic"
        assert task["skill_version"] == "1.0.0"

        task = wait_for(client, f"/api/skills/tasks/{task['id']}",
                        lambda item: item["status"] == "succeeded")
        assert task["output"]["score"] == 88
        assert task["skill"]["id"] == "content.traffic"
        assert task["artifacts"]["result"]

        invalid = client.post("/api/skills/content.traffic/run", json={
            "text": "太短", "input": {"max_chars": 1},
        })
        assert invalid.status_code == 422
        assert client.get("/api/skills/unknown.skill").status_code == 404


def test_skill_not_found():
    with pytest.raises(SkillNotFound):
        SkillRegistry(ROOT / "skills").get("nope.skill")
