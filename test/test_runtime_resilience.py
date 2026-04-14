import sys
import types
import unittest

sys.modules.setdefault("dotenv", types.SimpleNamespace(load_dotenv=lambda *args, **kwargs: None))

from src.core.llm_runtime import (
    _extract_textual_tool_calls,
    _normalize_messages_for_api,
)
from src.core.workflows import parse_json_response


class ParseJsonResponseTests(unittest.TestCase):
    def test_repairs_missing_list_closer_in_llm_json(self) -> None:
        malformed = """
        ```json
        {
          "decision": "collect",
          "save_to_topology": [],
          "save_to_nodes": [],
          "worker_agent_names": ["information-gathering-sub"],
          "worker_task_descriptions": [
            "目标对象: http://10.50.1.182:41327/\\n执行动作: 验证登录"
        }
        ```
        """

        parsed = parse_json_response(malformed)

        self.assertEqual(parsed["decision"], "collect")
        self.assertEqual(parsed["worker_agent_names"], ["information-gathering-sub"])
        self.assertEqual(
            parsed["worker_task_descriptions"],
            ["目标对象: http://10.50.1.182:41327/\n执行动作: 验证登录"],
        )

    def test_parses_regular_fenced_json(self) -> None:
        payload = """
        ```json
        {
          "findings": ["首页暴露测试账号"],
          "evidence": ["<!-- TODO: Delete the testing account (test:test). -->"]
        }
        ```
        """

        parsed = parse_json_response(payload)

        self.assertEqual(parsed["findings"], ["首页暴露测试账号"])
        self.assertEqual(parsed["evidence"][0], "<!-- TODO: Delete the testing account (test:test). -->")


class TextualToolCallRecoveryTests(unittest.TestCase):
    def test_extracts_textual_tool_call_payload(self) -> None:
        content = """
        [TOOL_CALL]
        {tool => "mcp__sandbox__execute_code", args => {
          --code "print(\\"hello\\")\\nprint(123)"
          --timeout 30
        }}
        [/TOOL_CALL]
        """

        cleaned_text, tool_calls = _extract_textual_tool_calls(content)

        self.assertEqual(cleaned_text, "")
        self.assertEqual(len(tool_calls), 1)
        self.assertEqual(tool_calls[0]["function"]["name"], "mcp__sandbox__execute_code")
        self.assertEqual(tool_calls[0]["function"]["arguments"]["timeout"], 30)
        self.assertIn('print("hello")', tool_calls[0]["function"]["arguments"]["code"])
        self.assertIn("\nprint(123)", tool_calls[0]["function"]["arguments"]["code"])

    def test_normalizes_recovered_tool_call_arguments_for_api(self) -> None:
        messages = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "text_tool_call_1",
                        "type": "function",
                        "function": {
                            "name": "mcp__sandbox__execute_code",
                            "arguments": {"code": "print(1)", "timeout": 30},
                        },
                    }
                ],
            }
        ]

        normalized = _normalize_messages_for_api(messages)

        self.assertIsInstance(normalized[0]["tool_calls"][0]["function"]["arguments"], str)
        self.assertIn('"timeout": 30', normalized[0]["tool_calls"][0]["function"]["arguments"])


if __name__ == "__main__":
    unittest.main()
