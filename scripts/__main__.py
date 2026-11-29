"""Entry points of the installed package: `screenctl …` and `ai-screen-mcp` (also `python -m ai_screen`)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def screenctl():
    import screenctl as cli
    cli.main()


def mcp():
    import mcp_server
    mcp_server.main()


if __name__ == "__main__":
    screenctl()
