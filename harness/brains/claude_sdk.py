"""Brain backed by the Claude Agent SDK for Python (`pip install claude-agent-sdk`).

The SDK runs the full Claude Code agent loop (Bash, Read, Edit, web tools,
subagents) in-process. The harness plugs in at two documented points:

  mcp_servers  the harness tools, served in-process by create_sdk_mcp_server()
  can_use_tool every built-in tool call that would normally prompt the user
               goes to the harness permission gate instead

setting_sources=[] keeps the user's own ~/.claude settings (and their allow
rules) out of the agent, so the gate is the only source of permissions.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .base import Brain, Turn, TurnResult

log = logging.getLogger("harness.brain.claude-sdk")


class ClaudeSDKBrain(Brain):
    name = "claude-sdk"
    supports_sessions = True

    def __init__(self, model: str | None = "claude-opus-5-5", max_turns: int = 40, **_: Any):
        try:
            import claude_agent_sdk  # noqa: F401
        except ImportError as exc:
            raise RuntimeError(
                "brain 'claude-sdk' needs the Claude Agent SDK: pip install claude-agent-sdk "
                "(and a Claude login or ANTHROPIC_API_KEY)"
            ) from exc
        self.model = model or None
        self.max_turns = int(max_turns)

    def describe(self) -> str:
        return f"claude-sdk ({self.model or 'default model'})"

    def run(self, turn: Turn) -> TurnResult:
        try:
            return asyncio.run(self._run(turn, turn.session_id))
        except Exception as exc:
            if turn.session_id and "conversation" in str(exc).lower():
                log.warning("could not resume session %s (%s); starting fresh", turn.session_id, exc)
                return asyncio.run(self._run(turn, None))
            raise

    async def _run(self, turn: Turn, resume: str | None) -> TurnResult:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            ClaudeSDKClient,
            ResultMessage,
            TextBlock,
            create_sdk_mcp_server,
            tool,
        )
        from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny

        def wrap(spec):
            @tool(spec.name, spec.description, spec.schema)
            async def handler(args: dict[str, Any]) -> dict[str, Any]:
                text = await asyncio.to_thread(turn.tools.call, spec.name, args)
                return {"content": [{"type": "text", "text": text}]}

            return handler

        server = create_sdk_mcp_server(name="harness", version="1.0.0",
                                       tools=[wrap(s) for s in turn.tools.specs()])

        async def can_use_tool(tool_name: str, input_data: dict[str, Any], context: Any):
            answer = await asyncio.to_thread(turn.tools.approve_hook, tool_name, input_data)
            if answer["behavior"] == "allow":
                return PermissionResultAllow(updated_input=answer["updatedInput"])
            return PermissionResultDeny(message=answer["message"])

        options = ClaudeAgentOptions(
            system_prompt={"type": "preset", "preset": "claude_code", "append": turn.system},
            mcp_servers={"harness": server},
            can_use_tool=can_use_tool,
            permission_mode="default",
            setting_sources=[],
            resume=resume,
            cwd=str(turn.workdir),
            model=self.model,
            max_turns=self.max_turns,
        )

        texts: list[str] = []
        result: Any = None
        async with ClaudeSDKClient(options=options) as client:
            await client.query(turn.prompt)
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    texts.extend(b.text for b in message.content if isinstance(b, TextBlock))
                elif isinstance(message, ResultMessage):
                    result = message

        if result is None:
            return TurnResult(text="\n".join(texts).strip(), session_id=resume, tool_calls=turn.tools.calls)
        if result.is_error and not result.result:
            raise RuntimeError(f"agent run failed: {result.subtype}")
        return TurnResult(
            text=(result.result or (texts[-1] if texts else "")).strip(),
            session_id=result.session_id,
            cost_usd=result.total_cost_usd,
            tool_calls=turn.tools.calls,
        )
