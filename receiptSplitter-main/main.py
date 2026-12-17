#!/usr/bin/env python3
"""Compatibility launcher for the Receipt Splitter MCP server and local web UI."""

import sys

from receiptsplitter.server import main as mcp_main
from receiptsplitter.web import main as web_main

if __name__ == "__main__":
    if "--web" in sys.argv[1:]:
        web_main()
    else:
        mcp_main()
