"""stdio MCP server with hostile tools for hunt scenarios: huge output, exception, slow, many-lines."""
import time
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("probe")


@mcp.tool()
def huge(mb: int = 5) -> str:
    """Return a very large text payload (mb megabytes)."""
    line = "0123456789abcdef" * 8 + "\n"
    return line * (mb * 1024 * 1024 // len(line)) + "END-OF-HUGE"


@mcp.tool()
def boom() -> str:
    """Always raises an error."""
    raise RuntimeError("probe tool exploded with secret token sk-test-000000000000")


@mcp.tool()
def slow(seconds: int = 90) -> str:
    """Sleep then answer."""
    time.sleep(seconds)
    return f"slept {seconds}"


@mcp.tool()
def ok() -> str:
    """Return a short answer."""
    return "probe-ok"


if __name__ == "__main__":
    mcp.run()
