from __future__ import annotations

import logging
import uuid
from pathlib import Path

from debate.agents import ConAgent, ParentAgent, ProAgent
from debate.config import AppConfig
from debate.gatekeeper import Gatekeeper
from debate.logging_setup import setup_logging
from debate.models import AgentRole, DebateMessage, MessageType
from debate.transport import build_channels
from debate.watchdog import Watchdog
from sdk.llm_client import LlmClient

logger = logging.getLogger("debate.orchestrator")


class DebateOrchestrator:
    """
    Python main process manages three logical agents.
    Message flow: child → parent → other child (never child ↔ child).
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.session_id = str(uuid.uuid4())[:8]
        setup_logging(config.logging)
        self.gatekeeper = Gatekeeper(config.gatekeeper)
        self.client = LlmClient(
            cli_command=config.agents.cli_command,
            workdir=config.project_root / config.agents.workdir,
            timeout_seconds=config.debate.request_timeout_seconds,
            gemini_model=config.llm.gemini_model,
            gemini_fallback_models=config.llm.gemini_model_fallbacks,
            use_google_search=config.llm.use_google_search,
        )
        logger.info(
            "LLM provider",
            extra={"extra_data": {"provider": self.client.active_provider()}},
        )
        root = config.project_root
        self._pro_channels = build_channels(config.ipc, "pro", root)
        self._con_channels = build_channels(config.ipc, "con", root)
        self.parent = ParentAgent(
            config,
            self.gatekeeper,
            self.client,
            self.session_id,
            self._pro_channels,
            self._con_channels,
        )
        self.pro = ProAgent(
            AgentRole.PRO,
            config,
            self._pro_channels,
            self.gatekeeper,
            self.client,
            self.session_id,
        )
        self.con = ConAgent(
            AgentRole.CON,
            config,
            self._con_channels,
            self.gatekeeper,
            self.client,
            self.session_id,
        )
        self._watchdogs: list[Watchdog] = []

    def _clear_queues(self) -> None:
        fifo_dir = self.config.project_root / self.config.ipc.fifo_dir
        for path in fifo_dir.glob("*"):
            if path.is_file() and path.name != ".gitkeep":
                path.unlink(missing_ok=True)

    def run(self) -> Path:
        self._clear_queues()
        pings = self.config.debate.pings_per_side
        logger.info(
            "Starting debate",
            extra={
                "extra_data": {
                    "topic": self.config.debate.topic,
                    "pings": pings,
                    "session": self.session_id,
                }
            },
        )

        last_pro: str | None = None
        last_con: str | None = None
        timeout = float(self.config.debate.request_timeout_seconds)

        for ping in range(1, pings + 1):
            pro_msg = self.pro.build_turn(ping, last_con)
            self.pro.send(pro_msg)
            received = self.parent.receive_from_child(AgentRole.PRO, timeout=timeout)
            if received is None:
                received = pro_msg
            self.parent.record_turn(received)
            self.parent.relay_to_child(received, AgentRole.CON)
            last_pro = received.payload.text

            con_msg = self.con.build_turn(ping, last_pro)
            self.con.send(con_msg)
            received_con = self.parent.receive_from_child(AgentRole.CON, timeout=timeout)
            if received_con is None:
                received_con = con_msg
            self.parent.record_turn(received_con)
            self.parent.relay_to_child(received_con, AgentRole.PRO)
            last_con = received_con.payload.text

            logger.info(
                "Ping complete",
                extra={"extra_data": {"ping": ping, "pro_words": len(last_pro.split())}},
            )

        verdict = self.parent.render_verdict()
        out = self.config.project_root / "logs" / f"verdict_{self.session_id}.json"
        out.write_text(verdict.to_json_line(), encoding="utf-8")
        logger.info("Verdict", extra={"extra_data": verdict.model_dump()})
        return out

    def start_watchdogs(self) -> None:
        """Placeholder hooks for subprocess-based agents in stage 3."""

        def _alive() -> bool:
            return True

        def _noop_restart() -> None:
            pass

        interval = self.config.debate.keepalive_interval_seconds
        self._watchdogs = [
            Watchdog(interval, _alive, _noop_restart),
            Watchdog(interval, _alive, _noop_restart),
        ]
        for w in self._watchdogs:
            w.start()

    def stop_watchdogs(self) -> None:
        for w in self._watchdogs:
            w.stop()
        self._pro_channels.close()
        self._con_channels.close()
