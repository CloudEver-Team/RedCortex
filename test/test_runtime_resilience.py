import sys
import types
import unittest

sys.modules.setdefault("dotenv", types.SimpleNamespace(load_dotenv=lambda *args, **kwargs: None))

from src.core.runtime.llm import (
    MCP_EXECUTE_CODE_TOOL_NAME,
    _extract_textual_tool_calls,
    _resolve_tool_request,
    _normalize_messages_for_api,
)
from src.core.orchestration.workflow_io import parse_json_response


class ParseJsonResponseTests(unittest.TestCase):
    def test_repairs_missing_list_closer_in_llm_json(self) -> None:
        malformed = """
        ```json
        {
          "plan": {
            "tasks": [
              {
                "owner": "web-vuln-agent",
                "description": "目标对象: http://10.50.1.182:41327/\\n执行动作: 验证登录"
              }
          }
        ```
        """

        parsed = parse_json_response(malformed)

        self.assertEqual(parsed["plan"]["tasks"][0]["owner"], "web-vuln-agent")
        self.assertEqual(
            parsed["plan"]["tasks"][0]["description"],
            "目标对象: http://10.50.1.182:41327/\n执行动作: 验证登录",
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


class ToolAliasResolutionTests(unittest.TestCase):
    def test_maps_execute_code_alias_when_tool_is_available(self) -> None:
        tool_name, arguments, meta = _resolve_tool_request(
            "execute_code",
            {"code": "print(1)"},
            available_tools={MCP_EXECUTE_CODE_TOOL_NAME},
        )

        self.assertEqual(tool_name, MCP_EXECUTE_CODE_TOOL_NAME)
        self.assertEqual(arguments["code"], "print(1)")
        self.assertTrue(meta["alias_applied"])
        self.assertEqual(meta["normalized_tool_name"], MCP_EXECUTE_CODE_TOOL_NAME)

    def test_rewrites_command_argument_to_terminal_wrapper(self) -> None:
        tool_name, arguments, meta = _resolve_tool_request(
            "execute_code",
            {"command": "curl -s http://target/"},
            available_tools={MCP_EXECUTE_CODE_TOOL_NAME},
        )

        self.assertEqual(tool_name, MCP_EXECUTE_CODE_TOOL_NAME)
        self.assertIn("toolset.terminal.new_session()", arguments["code"])
        self.assertIn("toolset.terminal.send_keys", arguments["code"])
        self.assertIn("curl -s http://target/", arguments["code"])
        self.assertEqual(meta["argument_rewrite"], "command_to_terminal_python")

    def test_keeps_unknown_alias_when_canonical_tool_is_unavailable(self) -> None:
        tool_name, arguments, meta = _resolve_tool_request(
            "execute_code",
            {"code": "print(1)"},
            available_tools={"mcp__sandbox__knowledge_search"},
        )

        self.assertEqual(tool_name, "execute_code")
        self.assertEqual(arguments["code"], "print(1)")
        self.assertTrue(meta["alias_applied"])


if __name__ == "__main__":
    unittest.main()
