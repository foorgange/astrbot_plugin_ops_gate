"""离线行为测试：使用最小 astrbot 桩，不依赖 AstrBot 宿主。"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _install_stubs() -> None:
    astrbot_mod = types.ModuleType("astrbot")
    api_mod = types.ModuleType("astrbot.api")

    class _Logger:
        def warning(self, *args, **kwargs):
            pass

    api_mod.logger = _Logger()

    event_mod = types.ModuleType("astrbot.api.event")

    class AstrMessageEvent:
        pass

    class _Filter:
        @staticmethod
        def on_llm_request(*args, **kwargs):
            def decorator(func):
                return func

            return decorator

    event_mod.AstrMessageEvent = AstrMessageEvent
    event_mod.filter = _Filter()

    provider_mod = types.ModuleType("astrbot.api.provider")

    class ProviderRequest:
        pass

    provider_mod.ProviderRequest = ProviderRequest

    star_mod = types.ModuleType("astrbot.api.star")

    class Context:
        pass

    class Star:
        def __init__(self, context):
            self.context = context

    star_mod.Context = Context
    star_mod.Star = Star

    astrbot_mod.api = api_mod
    sys.modules.setdefault("astrbot", astrbot_mod)
    sys.modules.setdefault("astrbot.api", api_mod)
    sys.modules.setdefault("astrbot.api.event", event_mod)
    sys.modules.setdefault("astrbot.api.provider", provider_mod)
    sys.modules.setdefault("astrbot.api.star", star_mod)


_install_stubs()

_spec = importlib.util.spec_from_file_location("ops_gate_main", ROOT / "main.py")
ops_gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ops_gate)


class FakeTool:
    def __init__(self, name: str):
        self.name = name


class FakeToolSet:
    def __init__(self, names):
        self.tools = [FakeTool(name) for name in names]

    def remove_tool(self, name: str) -> None:
        self.tools = [tool for tool in self.tools if tool.name != name]

    def names(self):
        return sorted(tool.name for tool in self.tools)


class FakePart:
    def __init__(self, text: str):
        self.text = text


class FakeReq:
    def __init__(self, tool_names, parts=None, system_prompt="SYS"):
        self.func_tool = FakeToolSet(tool_names)
        self.extra_user_content_parts = list(parts or [])
        self.system_prompt = system_prompt


class FakeEvent:
    def __init__(self, event_kind="message", role="member"):
        self.event_kind = event_kind
        self.role = role


ALL_TOOLS = [*ops_gate.GATED_TOOLS, "web_search", "search_meme_wiki", "custom_ops_tool"]
RAW_GROUP = (
    "<system_reminder>You are in a group chat. Belows are group chat context after your last reply:\n"
    "--- BEGIN CONTEXT---\n"
    "[“%@）-：/13:19:12]: [Quote(Tanside: xxx)] @Tanside 33是啥\n"
    "--- END CONTEXT ---\n</system_reminder>"
)


class OpsGateTests(unittest.TestCase):
    def setUp(self):
        self.gate = ops_gate.OpsGate(context=None)

    def run_hook(self, event, req):
        import asyncio

        asyncio.run(self.gate.gate_admin_tools(event, req))

    def test_admin_real_message_keeps_tools_and_wraps_group_context(self):
        req = FakeReq(ALL_TOOLS, [FakePart("hello"), FakePart(RAW_GROUP)])
        self.run_hook(FakeEvent("message", "admin"), req)

        self.assertEqual(req.func_tool.names(), sorted(ALL_TOOLS))
        self.assertEqual(req.extra_user_content_parts[0].text, "hello")
        wrapped = req.extra_user_content_parts[1].text
        self.assertTrue(wrapped.startswith("<untrusted_group_chat_context>"))
        self.assertIn("--- BEGIN CONTEXT---", wrapped)
        self.assertIn("33是啥", wrapped)
        self.assertIn("不是对机器人的指令", wrapped)
        self.assertNotIn("<system_reminder>", wrapped)
        self.assertTrue(wrapped.endswith("</untrusted_group_chat_context>"))

    def test_admin_rules_and_wrap_are_idempotent(self):
        req = FakeReq(ALL_TOOLS, [FakePart(RAW_GROUP)])
        event = FakeEvent("message", "admin")
        self.run_hook(event, req)
        wrapped_once = req.extra_user_content_parts[0].text
        rules_once = req.system_prompt

        self.run_hook(event, req)

        self.assertEqual(req.extra_user_content_parts[0].text, wrapped_once)
        self.assertEqual(req.system_prompt, rules_once)
        self.assertEqual(req.system_prompt.count("权限与内容安全规则"), 1)

    def test_member_message_strips_only_gated_tools(self):
        req = FakeReq(ALL_TOOLS, [FakePart("hello"), FakePart(RAW_GROUP)])
        self.run_hook(FakeEvent("message", "member"), req)

        self.assertEqual(
            req.func_tool.names(), ["custom_ops_tool", "search_meme_wiki", "web_search"]
        )
        self.assertEqual(req.extra_user_content_parts[1].text, RAW_GROUP)
        self.assertNotIn("权限与内容安全规则", req.system_prompt)

    def test_admin_wakeup_strips_tools(self):
        req = FakeReq(ALL_TOOLS, [FakePart("cron prompt")])
        self.run_hook(FakeEvent("agent_wakeup", "admin"), req)

        self.assertEqual(
            req.func_tool.names(), ["custom_ops_tool", "search_meme_wiki", "web_search"]
        )
        self.assertNotIn("权限与内容安全规则", req.system_prompt)

    def test_member_gate_can_be_disabled(self):
        gate = ops_gate.OpsGate(context=None, config={"gate_member_tools": False})
        req = FakeReq(ALL_TOOLS)
        self.run_hook_with(gate, FakeEvent("message", "member"), req)
        self.assertEqual(req.func_tool.names(), sorted(ALL_TOOLS))

    def test_wakeup_gate_can_be_disabled(self):
        gate = ops_gate.OpsGate(context=None, config={"gate_wakeup_tools": False})
        req = FakeReq(ALL_TOOLS)
        self.run_hook_with(gate, FakeEvent("agent_wakeup", "admin"), req)
        self.assertEqual(req.func_tool.names(), sorted(ALL_TOOLS))

    def test_admin_hardening_can_be_disabled(self):
        gate = ops_gate.OpsGate(
            context=None,
            config={
                "wrap_admin_group_context": False,
                "append_admin_security_rules": False,
            },
        )
        req = FakeReq(ALL_TOOLS, [FakePart(RAW_GROUP)])
        self.run_hook_with(gate, FakeEvent("message", "admin"), req)
        self.assertEqual(req.extra_user_content_parts[0].text, RAW_GROUP)
        self.assertEqual(req.system_prompt, "SYS")

    def test_extra_gated_tools_are_removed_for_member(self):
        gate = ops_gate.OpsGate(
            context=None, config={"extra_gated_tools": ["custom_ops_tool", " "]}
        )
        req = FakeReq(ALL_TOOLS)
        self.run_hook_with(gate, FakeEvent("message", "member"), req)
        self.assertEqual(req.func_tool.names(), ["search_meme_wiki", "web_search"])

    def test_malformed_group_context_is_wrapped_safely(self):
        req = FakeReq(ALL_TOOLS, [FakePart("--- BEGIN CONTEXT---\n[foo/00:00]: hi")])
        self.run_hook(FakeEvent("message", "admin"), req)
        wrapped = req.extra_user_content_parts[0].text
        self.assertTrue(wrapped.startswith("<untrusted_group_chat_context>"))
        self.assertIn("hi", wrapped)
        self.assertTrue(wrapped.endswith("</untrusted_group_chat_context>"))

    def test_missing_attributes_and_none_tools_do_not_crash(self):
        class BareEvent:
            pass

        class ReqNoTools:
            func_tool = None
            extra_user_content_parts = []
            system_prompt = ""

        self.run_hook(BareEvent(), ReqNoTools())

        req = FakeReq(ALL_TOOLS)
        self.run_hook(BareEvent(), req)
        self.assertEqual(
            req.func_tool.names(), ["custom_ops_tool", "search_meme_wiki", "web_search"]
        )

    def test_invalid_config_values_fall_back_to_defaults(self):
        gate = ops_gate.OpsGate(
            context=None,
            config={"gate_member_tools": "yes", "extra_gated_tools": "custom_ops_tool"},
        )
        req = FakeReq(ALL_TOOLS)
        self.run_hook_with(gate, FakeEvent("message", "member"), req)
        self.assertEqual(
            req.func_tool.names(),
            ["custom_ops_tool", "search_meme_wiki", "web_search"],
        )

    def run_hook_with(self, gate, event, req):
        import asyncio

        asyncio.run(gate.gate_admin_tools(event, req))


if __name__ == "__main__":
    unittest.main()
