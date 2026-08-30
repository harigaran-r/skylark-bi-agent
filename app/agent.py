from __future__ import annotations

import os
import json
import logging

import anthropic

from .prompts import SYSTEM_PROMPT
from .tools import TOOL_SPECS, TOOL_IMPL

logger = logging.getLogger("agent")

MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")
MAX_TOOL_ROUNDS = 6


class Agent:
    def __init__(self):
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set.")
        self.client = anthropic.Anthropic(api_key=api_key)

    def _execute_tool(self, name: str, tool_input: dict) -> dict:
        fn = TOOL_IMPL.get(name)
        if fn is None:
            return {"error": f"Unknown tool '{name}'"}
        try:
            return fn(**tool_input)
        except Exception as e:  # noqa: BLE001 - surface to the model, don't crash the chat
            logger.exception("Tool %s failed", name)
            return {"error": f"{type(e).__name__}: {e}"}

    def run(self, history: list[dict]) -> tuple[str, list[dict]]:
        """
        history: list of {"role": "user"|"assistant", "content": str | list}
        Returns (assistant_text, updated_history)
        """
        messages = list(history)

        for _ in range(MAX_TOOL_ROUNDS):
            response = self.client.messages.create(
                model=MODEL,
                max_tokens=1500,
                system=SYSTEM_PROMPT,
                tools=TOOL_SPECS,
                messages=messages,
            )

            if response.stop_reason != "tool_use":
                text = "".join(
                    block.text for block in response.content if block.type == "text"
                )
                messages.append({"role": "assistant", "content": response.content})
                return text, messages

            # Model wants to use one or more tools
            messages.append({"role": "assistant", "content": response.content})
            tool_results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                logger.info("Tool call: %s(%s)", block.name, json.dumps(block.input)[:200])
                result = self._execute_tool(block.name, block.input)
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(result, default=str),
                    }
                )
            messages.append({"role": "user", "content": tool_results})

        # Safety valve: too many tool rounds, force a final answer
        response = self.client.messages.create(
            model=MODEL,
            max_tokens=1000,
            system=SYSTEM_PROMPT
            + "\n\nYou have made several tool calls already. Answer now with what you have.",
            messages=messages,
        )
        text = "".join(block.text for block in response.content if block.type == "text")
        messages.append({"role": "assistant", "content": response.content})
        return text, messages
