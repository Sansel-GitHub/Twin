"""Twin 对外 MCP 服务的工具清单（不依赖 mcp 包，管理页可以直接读）。"""

MCP_SERVER_NAME = "twin"
MCP_SERVER_TITLE = "Twin 数字分身内容平台"
MCP_INSTRUCTIONS = (
    "Twin 是本机的内容与任务中枢。用这些工具读取内容管理里的转写/OCR 文字、"
    "查看分析结果、运行 Skill、给内容归类、触发重新分析，或查询任务与已注册的本地工具。"
    "所有调用都走 Twin 的本机 HTTP API，不经过云端。"
)

MCP_TOOLS = [
    {
        "name": "twin_health",
        "description": "检查 Twin 服务是否在线，返回版本、网关模式和模型配置。",
    },
    {
        "name": "content_list",
        "description": "列出内容管理里的本机文字（录音、视频链接、图片 OCR），带来源时间、属性、预览和分析状态。",
    },
    {
        "name": "content_get",
        "description": "按内容 ID 读取一条内容的完整信息；include_text=true 时同时返回逐字稿/OCR 全文。",
    },
    {
        "name": "content_analyze",
        "description": "按内容 ID 重新排队本地千问流量分析；返回任务状态，稍后再用 content_get 看结果。",
    },
    {
        "name": "skills_list",
        "description": "列出 Twin 已注册的 Skill：判断方法、版本、输入/输出字段和可用状态。",
    },
    {
        "name": "skill_run",
        "description": "用指定 Skill 分析一段文字，返回异步任务；再用 skill_result 取结果。",
    },
    {
        "name": "skill_result",
        "description": "读取一次 Skill 运行的状态、输出与产物。",
    },
    {
        "name": "collections_list",
        "description": "列出内容集合（我的创作 / 草稿灵感）及各自的内容数量。",
    },
    {
        "name": "collection_items",
        "description": "读取一个集合里的内容、汇总数据和稳定字段。",
    },
    {
        "name": "collection_tag",
        "description": "把一条内容加入或移出一个集合；不会删除内容本身。",
    },
    {
        "name": "task_list",
        "description": "列出 Twin 最近任务，可按 queued/running/succeeded/failed 过滤。",
    },
    {
        "name": "tools_list",
        "description": "列出 Twin 已注册的本地工具、版本、可用状态和允许的调用方。",
    },
    {
        "name": "creation_list",
        "description": "列出「我的创作」集合的内容、平台数据与互动率，供 Agent 做增长分析。",
    },
    {
        "name": "creation_tag",
        "description": "给一条内容打「我的创作」「草稿灵感」或其它标签。",
    },
    {
        "name": "creation_metrics",
        "description": "补录一条创作内容的播放、点赞、收藏、评论和发布时间。",
    },
]
