"""Start the CAD/CAE Copilot MCP server with projects kept in the user's home folder."""
import os
import sys


def main() -> int:
    # The server's own default lies inside the uvx environment, which an update replaces.
    os.environ.setdefault("AIENG_PLATFORM_DATA", os.path.expanduser(os.path.join("~", ".aieng-workbench")))
    from app.mcp_server import main as serve

    return serve(sys.argv[1:])
