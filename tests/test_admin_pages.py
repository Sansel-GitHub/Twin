def authenticated(client, settings):
    settings.tools_token = "test-tools-token"
    client.headers.update({"Authorization": "Bearer test-tools-token"})
    return client


def test_admin_pages_share_navigation_and_style(client, settings):
    client = authenticated(client, settings)
    for path in ("/chat", "/content", "/skills", "/setup", "/feishu/tasks", "/api", "/mcp"):
        response = client.get(path)
        assert response.status_code == 200, path
        text = response.text
        assert "Twin" in text and "管理入口" in text
        assert 'href="/static/admin.css"' in text
        assert 'class="admin-main admin-frame' in text
        assert 'href="/chat"' in text
        assert 'href="/content"' in text
        assert 'href="/skills"' in text
        assert 'href="/setup"' in text
        assert 'href="/mcp"' in text
        assert 'href="/api"' in text
    assert "接口目录" in client.get("/api").text
    assert client.get("/creation").status_code == 404
    assert "和 Twin 聊聊" in client.get("/chat").text
    assert "判断方法" in client.get("/skills").text
    content_page = client.get("/content").text
    assert 'id="filter"' in content_page
    # 断言页面用到的接口契约，而不是内部函数名：改名不该让测试红，撤掉功能才该红。
    assert "/collections/" in content_page
    mcp_page = client.get("/mcp").text
    assert "已暴露工具" in mcp_page
    assert "外部 MCP 服务" in mcp_page
    assert "Twin 作为 Client / Host" in mcp_page


def test_mcp_status_reports_the_stdio_server(client, settings):
    client = authenticated(client, settings)
    response = client.get("/api/mcp/status")
    assert response.status_code == 200
    data = response.json()
    assert data["available"] is True
    assert data["server_name"] == "twin"
    assert data["transport"] == "stdio"
    assert data["args"] == ["-m", "twin.mcp_server"]
    assert data["config"]["mcpServers"]["twin"]["command"] == data["command"]
    assert {"content_list", "content_get", "content_analyze", "skills_list", "skill_run", "skill_result",
            "collections_list", "collection_items", "collection_tag",
            "task_list",
            "creation_list", "creation_tag", "creation_metrics"} <= {
        tool["name"] for tool in data["tools"]
    }
    assert "serverName: twin" in data["dsh_patch"]


def test_api_index_exposes_content_detail_route(client, settings):
    client = authenticated(client, settings)
    spec = client.get("/openapi.json").json()
    assert "/api/content/{content_id}" in spec["paths"]
    assert "/api/mcp/status" in spec["paths"]


def test_admin_layout_is_shared_and_has_one_width(client, settings):
    client = authenticated(client, settings)
    css = client.get("/static/admin.css")
    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert "--admin-max: 1240px" in css.text
    assert "--admin-gutter: 20px" in css.text
    assert "--admin-header-height: 62px" in css.text


def test_static_assets_are_served_by_one_route(client, settings):
    client = authenticated(client, settings)
    script = client.get("/static/admin.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    assert "global.Admin" in script.text
    assert client.get("/static/missing.js").status_code == 404
