"""Wheel build hook: pack the built web UI (web/dist) into the wheel's data folder when it has been built.

The UI is built by `npm run build` (scripts/release.sh does it). A source build without it, such as
`uv tool install git+...`, still works: it just has no web UI, as before."""
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class WebUIHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        dist = Path(self.root) / "web" / "dist"
        if (dist / "index.html").is_file():
            build_data["force_include"][str(dist)] = "qa_agents_data/web/dist"
