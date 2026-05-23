from __future__ import annotations

import json
import re

from debate.agent_base import BaseAgent
from debate.config import AppConfig
from debate.gatekeeper import Gatekeeper
from debate.models import (
    AgentRole,
    Citation,
    DebateMessage,
    DebatePayload,
    MessageType,
    VerdictMessage,
    VerdictPayload,
)
from debate.transport import ChannelPair
from sdk.claude_client import ClaudeAgentClient


class ProAgent(BaseAgent):
    def system_prompt(self) -> str:
        d = self.config.debate
        return f"""You are the PRO debater in a formal film debate.
Topic: {d.topic}
Your position: {d.pro_side} is the greater film.
Rules: Be respectful and politically appropriate. Under {d.max_words_per_turn} words per turn.
You MUST cite at least one credible web source per turn (title + URL).
Address the opponent's last argument directly. Never agree that Shawshank is better.
Output ONLY valid JSON matching this schema:
{{"text": "...", "citations": [{{"title": "...", "url": "https://..."}}]}}
"""

    def build_turn(self, ping: int, opponent_text: str | None) -> DebateMessage:
        prompt = (
            f"Ping {ping} for {self.config.debate.pro_side}. "
            f"Opponent last said: {opponent_text or 'Opening statement — open the debate.'}"
        )
        raw = self.invoke_llm(prompt)
        payload = _parse_debate_payload(raw, ping)
        return DebateMessage(
            type=MessageType.TURN,
            from_role=AgentRole.PRO,
            to_role=AgentRole.PARENT,
            session_id=self.session_id,
            turn_id=self.next_turn_id(),
            payload=payload,
        )


class ConAgent(BaseAgent):
    def system_prompt(self) -> str:
        d = self.config.debate
        return f"""You are the CON debater in a formal film debate.
Topic: {d.topic}
Your position: {d.con_side} is the greater film.
Rules: Be respectful and politically appropriate. Under {d.max_words_per_turn} words per turn.
You MUST cite at least one credible web source per turn (title + URL).
Address the opponent's last argument directly. Never agree that The Godfather is better.
Output ONLY valid JSON matching this schema:
{{"text": "...", "citations": [{{"title": "...", "url": "https://..."}}]}}
"""

    def build_turn(self, ping: int, opponent_text: str | None) -> DebateMessage:
        prompt = (
            f"Ping {ping} for {self.config.debate.con_side}. "
            f"Opponent last said: {opponent_text or 'Opening statement — open the debate.'}"
        )
        raw = self.invoke_llm(prompt)
        payload = _parse_debate_payload(raw, ping)
        return DebateMessage(
            type=MessageType.TURN,
            from_role=AgentRole.CON,
            to_role=AgentRole.PARENT,
            session_id=self.session_id,
            turn_id=self.next_turn_id(),
            payload=payload,
        )


class ParentAgent(BaseAgent):
    """Judge/host — relays messages, no tie allowed."""

    def __init__(
        self,
        config: AppConfig,
        gatekeeper: Gatekeeper,
        client: ClaudeAgentClient,
        session_id: str,
        pro_channel: ChannelPair,
        con_channel: ChannelPair,
    ) -> None:
        super().__init__(AgentRole.PARENT, config, None, gatekeeper, client, session_id)
        self._pro = pro_channel
        self._con = con_channel
        self._history: list[str] = []

    def system_prompt(self) -> str:
        return f"""You are the PARENT judge in a mediated debate.
Topic: {self.config.debate.topic}
You do NOT debate. You relay arguments between pro and con.
You must NOT declare a tie. Pick a winner by PERSUASION SKILL only (like the TV game 'The truth is a lie').
Output verdict JSON only when asked:
{{"winner": "pro"|"con", "pro_score": 0-100, "con_score": 0-100, "rationale": "...", "persuasion_notes": "..."}}
Scores must differ. winner must match the higher score.
"""

    def relay_to_child(self, message: DebateMessage, target: AgentRole) -> None:
        relay = message.model_copy(
            update={
                "type": MessageType.RELAY,
                "from_role": AgentRole.PARENT,
                "to_role": target,
            }
        )
        channel = self._pro if target == AgentRole.PRO else self._con
        channel.parent_to_child.write(relay)

    def receive_from_child(self, role: AgentRole, timeout: float) -> DebateMessage | None:
        channel = self._pro if role == AgentRole.PRO else self._con
        return channel.child_to_parent.read(timeout=timeout)

    def record_turn(self, message: DebateMessage) -> None:
        side = message.from_role.value
        self._history.append(f"[{side}] {message.payload.text}")

    def render_verdict(self) -> VerdictMessage:
        transcript = "\n".join(self._history[-40:])
        prompt = (
            "The debate is complete. Declare a winner by persuasion only. "
            f"Transcript:\n{transcript}"
        )
        raw = self.invoke_llm(prompt)
        data = _extract_json(raw)
        winner = AgentRole(data["winner"])
        if winner not in (AgentRole.PRO, AgentRole.CON):
            raise ValueError("Judge must pick pro or con")
        pro_score = float(data["pro_score"])
        con_score = float(data["con_score"])
        if pro_score == con_score:
            pro_score, con_score = pro_score + 1, con_score
        return VerdictMessage(
            session_id=self.session_id,
            payload=VerdictPayload(
                winner=winner,
                pro_score=pro_score,
                con_score=con_score,
                rationale=data["rationale"],
                persuasion_notes=data["persuasion_notes"],
            ),
        )


def _extract_json(text: str) -> dict:
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        raise ValueError("No JSON object in model output")
    return json.loads(match.group())


def _parse_debate_payload(raw: str, ping: int) -> DebatePayload:
    data = _extract_json(raw)
    citations = [Citation.model_validate(c) for c in data.get("citations", [])]
    if not citations:
        raise ValueError("Each turn must include at least one citation")
    return DebatePayload(
        text=data["text"],
        ping_number=ping,
        citations=citations,
    )
