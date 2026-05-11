from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Callable

from app.core.templates import (
    build_followup,
    build_initial_analysis,
    build_rca_summary,
    build_system_prompt,
)

TOOL_CALL_PATTERN = re.compile(
    r"TOOL_CALL:\s*(\{.*?\})", re.DOTALL
)

MAX_TOOL_ITERATIONS = 5


class DialogueManager:
    def __init__(self, llm_client: Any) -> None:
        self._llm = llm_client
        self._history: list[dict[str, str]] = []
        self._context: str = ""
        self._tools: dict[str, Callable] = {}
        self._time_range: tuple[datetime, datetime] | None = None

    def new_session(
        self,
        context: str,
        time_range: tuple[datetime, datetime] | None = None,
        tools: dict[str, Callable] | None = None,
    ) -> None:
        """Начать новую сессию расследования инцидента."""
        self._context = context
        self._history = []
        self._time_range = time_range
        self._tools = tools or {}

    def initial_analysis(self) -> str:
        """Запустить первичный анализ инцидента."""
        user_msg = build_initial_analysis(self._context)
        return self._run_react_loop(user_msg)

    def chat(self, user_message: str) -> str:
        """Ответить на вопрос инженера в рамках текущей сессии."""
        prompt = build_followup(self._context, user_message)
        return self._run_react_loop(prompt)

    def generate_rca(self) -> str:
        """Сгенерировать итоговый RCA-отчёт."""
        history_text = self._format_history()
        prompt = build_rca_summary(self._context, history_text)
        return self._run_react_loop(prompt, add_to_history=False)

    def _run_react_loop(
        self, user_content: str, add_to_history: bool = True
    ) -> str:
        messages = self._build_messages(user_content)

        for _ in range(MAX_TOOL_ITERATIONS):
            response = self._llm.complete(messages)
            tool_match = TOOL_CALL_PATTERN.search(response)

            if not tool_match:
                break

            tool_result = self._execute_tool_call(tool_match.group(1))
            tool_observation = f"\nРезультат инструмента:\n{tool_result}\n"

            messages.append({"role": "assistant", "content": response})
            messages.append({"role": "user", "content": tool_observation})

        if add_to_history:
            self._history.append({"role": "user", "content": user_content})
            self._history.append({"role": "assistant", "content": response})

        return response

    def _build_messages(self, user_content: str) -> list[dict]:
        messages = [{"role": "system", "content": build_system_prompt()}]
        messages.extend(self._history[-10:])  # последние 5 пар
        messages.append({"role": "user", "content": user_content})
        return messages

    def _execute_tool_call(self, json_str: str) -> str:
        try:
            call = json.loads(json_str)
            tool_name = call.get("tool", "")
            params = call.get("params", {})
        except json.JSONDecodeError as exc:
            return f"Ошибка разбора TOOL_CALL: {exc}"

        if tool_name not in self._tools:
            available = ", ".join(self._tools.keys()) or "инструменты не подключены"
            return f"Инструмент '{tool_name}' не найден. Доступны: {available}"

        try:
            result = self._tools[tool_name](**params)
            if isinstance(result, list):
                return json.dumps(result[:30], ensure_ascii=False, indent=2)
            return str(result)
        except Exception as exc:
            return f"Ошибка выполнения '{tool_name}': {exc}"

    def _format_history(self) -> str:
        lines = []
        for msg in self._history:
            role = "Инженер" if msg["role"] == "user" else "Ассистент"
            lines.append(f"**{role}:** {msg['content'][:500]}")
        return "\n\n".join(lines)

    @property
    def history(self) -> list[dict]:
        return list(self._history)

    @property
    def context(self) -> str:
        return self._context
