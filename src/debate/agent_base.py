from __future__ import annotations

import logging
import os
from abc import ABC, abstractmethod

from debate.config import AppConfig
from debate.gatekeeper import Gatekeeper
from debate.models import AgentRole, DebateMessage, MessageType
from debate.transport import ChannelPair
from sdk.claude_client import ClaudeAgentClient

logger = logging.getLogger("debate.agent")


class BaseAgent(ABC):
    """Shared behavior for pro, con, and parent agents."""

    def __init__(
        self,
        role: AgentRole,
        config: AppConfig,
        channels: ChannelPair | None,
        gatekeeper: Gatekeeper,
        client: ClaudeAgentClient,
        session_id: str,
    ) -> None:
        self.role = role
        self.config = config
        self.channels = channels
        self.gatekeeper = gatekeeper
        self.client = client
        self.session_id = session_id
        self._turn = 0

    @abstractmethod
    def system_prompt(self) -> str: ...

    def next_turn_id(self) -> int:
        self._turn += 1
        return self._turn

    def invoke_llm(self, user_prompt: str) -> str:
        self.gatekeeper.check(self.role)
        system = self.system_prompt()
        if os.environ.get("ANTHROPIC_API_KEY"):
            response = self.client.prompt_api(system, user_prompt)
        else:
            try:
                response = self.client.prompt(system, user_prompt)
            except (RuntimeError, FileNotFoundError, TimeoutError) as exc:
                raise RuntimeError(
                    "Claude CLI failed and no ANTHROPIC_API_KEY in .env. "
                    "Either install Claude CLI or set ANTHROPIC_API_KEY and run: "
                    "pip install -r requirements.txt"
                ) from exc
        self.gatekeeper.record(self.role)
        return response.text

    def send(self, message: DebateMessage) -> None:
        if self.channels is None:
            raise RuntimeError("Parent agent does not use child channels directly")
        self.channels.child_to_parent.write(message)

    def receive(self, timeout: float | None = None) -> DebateMessage | None:
        if self.channels is None:
            return None
        return self.channels.parent_to_child.read(timeout=timeout)
