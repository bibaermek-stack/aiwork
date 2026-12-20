"""Who performs an action. Human-only operations check `Actor.is_human`."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Actor:
    kind: str  # human | agent | system | mcp
    name: str

    @property
    def label(self) -> str:
        return f"{self.kind}:{self.name}"

    @property
    def is_human(self) -> bool:
        return self.kind == "human"


SYSTEM = Actor("system", "system")


def operator(name: str = "operator") -> Actor:
    return Actor("human", name)


def agent(name: str) -> Actor:
    return Actor("agent", name)


MCP = Actor("mcp", "claude")


class HumanRequired(PermissionError):
    """Raised when an agent/MCP caller attempts an action reserved for a human operator."""
