import mimetypes
import os
import sys
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from twin.api.tools import require_owner
from twin.config import ROOT
from twin.mcp_catalog import MCP_TOOLS

router = APIRouter(dependencies=[Depends(require_owner)])

STATIC_DIR = Path(__file__).resolve().parents[1] / "static"


def _mcp_version() -> str:
    try:
        return version("mcp")
    except PackageNotFoundError:
        return ""


@router.get("/static/{name}", include_in_schema=False)
def static_asset(name: str):
    path = (STATIC_DIR / name).resolve()
    if path.parent != STATIC_DIR or not path.is_file():
        raise HTTPException(status_code=404, detail="static asset not found")
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0])


@router.get("/api", include_in_schema=False)
def api_page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "api.html",
                        media_type="text/html")


@router.get("/mcp", include_in_schema=False)
def mcp_page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "mcp.html",
                        media_type="text/html")


@router.get("/api/mcp/status", tags=["mcp"])
def mcp_status(request: Request):
    settings = request.app.state.settings
    available = find_spec("mcp") is not None
    base_url = os.getenv("TWIN_MCP_BASE_URL", "http://127.0.0.1:2345").rstrip("/")
    command = sys.executable
    cwd = str(ROOT)
    has_token = bool(settings.tools_token or os.getenv("TWIN_TOOLS_TOKEN"))
    env = {"TWIN_MCP_BASE_URL": base_url}
    if has_token:
        env["TWIN_TOOLS_TOKEN"] = "<你的 TWIN_TOOLS_TOKEN>"

    config = {
        "mcpServers": {
            "twin": {
                "command": command,
                "args": ["-m", "twin.mcp_server"],
                "cwd": cwd,
                "env": env,
            }
        }
    }
    token_line = (
        "          TWIN_TOOLS_TOKEN: '<你的 TWIN_TOOLS_TOKEN>'\n" if has_token else ""
    )
    dsh_patch = (
        "- insert:\n"
        "    - id: twin-mcp\n"
        "      name: '@deepseek-ai/dsh-mcp-client'\n"
        "      config:\n"
        "        serverName: twin\n"
        "        transport: stdio\n"
        f"        command: {command}\n"
        "        args: ['-m', 'twin.mcp_server']\n"
        f"        cwd: {cwd}\n"
        "        env:\n"
        f"          TWIN_MCP_BASE_URL: {base_url}\n"
        f"{token_line}"
        "        toolCallTimeoutMs: 120000\n"
        "        failOnStartupError: true\n"
    )
    return {
        "available": available,
        "mcp_version": _mcp_version(),
        "server_name": "twin",
        "title": "Twin 数字分身内容平台",
        "transport": "stdio",
        "command": command,
        "args": ["-m", "twin.mcp_server"],
        "cwd": cwd,
        "base_url": base_url,
        "has_token": has_token,
        "tools": MCP_TOOLS,
        "config": config,
        "dsh_patch": dsh_patch,
        "install_hint": "" if available else (
            ".venv/bin/python -m pip install 'mcp>=2.3,<3'"
        ),
    }
