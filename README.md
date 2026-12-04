# Twin — 数字分身内容平台

把「我」的作品、阅读与思考数字化，让一个越来越懂我的分身，持续产出能获客、能建立影响力的内容。

完整设计见 [PRD.md](PRD.md)。

## 当前状态

P0 地基：任务引擎、事件总线、网关客户端、Qdrant 四命名空间、模型路由表、飞书 webhook 骨架。

## 快速开始

```bash
# 1. 环境
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt

# 2. 配置
cp .env.example .env
# 按需填写网关地址、模型名、飞书应用凭据

# 3. 网关体检（需要网关在运行）
python scripts/gateway_check.py

# 4. 启动
uvicorn twin.main:app --port 2345
```

- 健康检查：`GET http://127.0.0.1:2345/healthz`
- 任务列表：`GET http://127.0.0.1:2345/api/tasks`
- 模型路由：`GET http://127.0.0.1:2345/api/routes`
- 事件流（SSE）：`GET http://127.0.0.1:2345/api/events`
- 飞书回调地址：`POST /feishu/events`

## 目录

```
twin/
├── config.py        # 环境配置
├── db.py            # SQLite 引擎
├── models.py        # Task / Item / ModelRoute
├── events.py        # 事件总线
├── tasks.py         # 任务状态机
├── gateway.py       # OpenAI 兼容网关客户端
├── knowledge.py     # Qdrant 四命名空间（me/books/method/benchmark）
├── api/             # HTTP 接口
└── main.py          # 应用装配
docs/modules.yaml    # 模块清单（维护员与后台的共同依据）
scripts/gateway_check.py
tests/
```

## 测试

```bash
pytest -q
```
