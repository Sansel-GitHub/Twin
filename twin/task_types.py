"""任务类型常量。

任务类型是跨层契约：飞书收件、内容入库、Skills、Tools 和任务页都要按它筛选。
以前它们散落在各自的模块里，领域层为了拿一个字符串反过来 import 飞书适配器，
现在集中在这里，任何一层都只依赖这个中性模块。
"""

RECORDING_TASK = "feishu.recording"
LINK_TASK = "feishu.link"
IMAGE_TASK = "feishu.image"
CHAT_TASK = "feishu.chat"
CHAT_RESET_TASK = "feishu.chat.reset"
TAG_TASK = "feishu.tag"
TEXT_TASK = "feishu.text"
PUBLISH_TASK = "feishu.publish"
MCP_TRANSCRIBE_TASK = "mcp.transcribe"
SKILL_TASK_TYPE = "skill.run"
