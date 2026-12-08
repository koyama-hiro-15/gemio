import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import openai
import pytest

from gemio.core.agent import ChatAgent
from gemio.core.llm_client import LLMClient, TokenUsageTracker
from gemio.core.llm_types import (
    ChatMessage,
    GenerationConfig,
    TokenUsage,
    ToolCall,
    ToolResult,
)
from gemio.core.openai_client import (
    DEFAULT_DUMMY_OPENAI_API_KEY,
    DEFAULT_OPENAI_TIMEOUT,
    OpenAICompatClient,
)


def _make_httpx_response(status_code: int) -> httpx.Response:
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return httpx.Response(status_code, request=req)


def _make_openai_response(
    *,
    content: str | None = "",
    tool_calls: list[Any] | None = None,
    reasoning_content: str | None = None,
    reasoning: str | None = None,
    usage: Any = None,
) -> SimpleNamespace:
    msg = SimpleNamespace(
        content=content,
        tool_calls=tool_calls,
    )
    if reasoning_content is not None:
        msg.reasoning_content = reasoning_content
    if reasoning is not None:
        msg.reasoning = reasoning
    return SimpleNamespace(
        choices=[SimpleNamespace(message=msg)],
        usage=usage,
    )


def test_openai_client_initialization_api_key_base_url_and_mvp_defaults(monkeypatch):
    """
    1. OpenAICompatClient が LLMClient を継承し provider_name == "openai" であること
    2. model_name が空文字なら ValueError となり、Gemini エイリアスは一切適用されないこと
    3. api_key / OPENAI_API_KEY 未設定時はダミーキー "not-needed" で補完され、max_retries=0 で初期化されること
    4. MVP 対象外機能（supports_thinking, count_tokens, get_model_info, list_available_models）の既定動作
    """
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    with pytest.raises(ValueError, match="model_name"):
        OpenAICompatClient(model_name="   ")

    with patch("openai.OpenAI") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk

        # キー・base_url ともに未設定 -> ダミーキー補完、base_url=None、エイリアス非適用
        client = OpenAICompatClient(model_name="  default  ")
        assert isinstance(client, LLMClient)
        assert client.provider_name == "openai"
        assert client.model_name == "default"
        mock_sdk_cls.assert_called_once_with(
            api_key=DEFAULT_DUMMY_OPENAI_API_KEY,
            base_url=None,
            timeout=DEFAULT_OPENAI_TIMEOUT,
            max_retries=0,
        )

        # MVP 既定値メソッド群の検証
        assert client.supports_thinking() is False
        assert client.count_tokens([ChatMessage.user("hello")]) is None
        assert client.get_model_info() is None
        assert client.get_cached_model_info() is None

        catalog = client.list_available_models()
        assert len(catalog) == 1
        assert catalog[0].model_id == "default"
        assert catalog[0].is_dynamic is False
        assert client.get_cached_models() == catalog

        client.set_model("  qwen2.5-coder:14b  ")
        assert client.model_name == "qwen2.5-coder:14b"
        assert client.list_available_models()[0].model_id == "qwen2.5-coder:14b"

        with pytest.raises(ValueError, match="model_name"):
            client.set_model("  ")

        client.close()
        mock_sdk.close.assert_called_once()

    # 環境変数フォールバックおよび明示引数の優先順位確認
    monkeypatch.setenv("OPENAI_API_KEY", "env-key-123")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:11434/v1")
    with patch("openai.OpenAI") as mock_sdk_cls:
        OpenAICompatClient(model_name="llama3.3", timeout=45.0)
        mock_sdk_cls.assert_called_once_with(
            api_key="env-key-123",
            base_url="http://localhost:11434/v1",
            timeout=45.0,
            max_retries=0,
        )

    with patch("openai.OpenAI") as mock_sdk_cls:
        OpenAICompatClient(
            model_name="gpt-4o",
            api_key="explicit-key",
            base_url="https://example.invalid/v1",
        )
        mock_sdk_cls.assert_called_once_with(
            api_key="explicit-key",
            base_url="https://example.invalid/v1",
            timeout=DEFAULT_OPENAI_TIMEOUT,
            max_retries=0,
        )


def test_openai_client_message_tool_conversion_roundtrip_and_usage_normalization():
    """
    1. system_instruction・user・assistant(tool_calls含む)・tool(複数ToolResult・非str結果) の変換
    2. response_mime_type=="text/plain" 時に response_format を送らず、"application/json" 時のみ送ること
    3. tool_calls の id 補完・空文字引数・reasoning_content・usage 詳細(reasoning_tokens/cached_tokens)の正規化
    """

    def read_file(file_path: str) -> str:
        """
        ファイルを読み込みます。

        Args:
            file_path: 読み込むファイルパス。
        """
        return ""

    with patch("openai.OpenAI") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        client = OpenAICompatClient(model_name="gpt-4o-mini")

        usage_obj = SimpleNamespace(
            prompt_tokens=1200,
            completion_tokens=180,
            total_tokens=0,  # 0 でも prompt + completion から自動合算されること
            completion_tokens_details=SimpleNamespace(reasoning_tokens=40),
            prompt_tokens_details=SimpleNamespace(cached_tokens=300),
        )
        resp_tool = _make_openai_response(
            content="",
            reasoning_content="まずは設定ファイルを確認しよう。",
            tool_calls=[
                SimpleNamespace(
                    id="call_abc",
                    function=SimpleNamespace(
                        name="read_file",
                        arguments='{"file_path": "README.md"}',
                    ),
                ),
                SimpleNamespace(
                    id="",
                    function=SimpleNamespace(
                        name="read_file",
                        arguments="",
                    ),
                ),
            ],
            usage=usage_obj,
        )
        resp_final = _make_openai_response(
            content='{"ok": true}',
            usage=SimpleNamespace(prompt_tokens=1500, completion_tokens=50, total_tokens=1550),
        )
        mock_sdk.chat.completions.create.side_effect = [resp_tool, resp_final]

        cfg = GenerationConfig(
            system_instruction="あなたは優秀なアシスタントです。",
            tools=(read_file,),
            temperature=0.2,
            response_mime_type="text/plain",
            max_output_tokens=2048,
        )
        r1 = client.generate([ChatMessage.user("READMEを確認して")], config=cfg)

        first_kwargs = mock_sdk.chat.completions.create.call_args_list[0].kwargs
        assert first_kwargs["model"] == "gpt-4o-mini"
        assert first_kwargs["temperature"] == 0.2
        assert first_kwargs["max_tokens"] == 2048
        assert "response_format" not in first_kwargs
        assert len(first_kwargs["tools"]) == 1
        assert first_kwargs["tools"][0]["function"]["name"] == "read_file"
        assert first_kwargs["messages"] == [
            {"role": "system", "content": "あなたは優秀なアシスタントです。"},
            {"role": "user", "content": "READMEを確認して"},
        ]

        assert r1.has_tool_calls is True
        assert r1.thoughts == ("まずは設定ファイルを確認しよう。",)
        assert r1.tool_calls == (
            ToolCall(name="read_file", arguments={"file_path": "README.md"}, id="call_abc"),
            ToolCall(name="read_file", arguments={}, id="call_1"),
        )
        assert r1.usage == TokenUsage(
            prompt_tokens=1200,
            completion_tokens=180,
            thoughts_tokens=40,
            cached_tokens=300,
            tool_use_tokens=0,
            total_tokens=1380,
        )
        assert client.token_tracker.last_prompt_tokens == 1200

        # 2ターン目: assistant_message + 複数 ToolResult（dict / None / str）+ application/json
        assert r1.assistant_message is not None
        r2 = client.generate(
            [
                ChatMessage.user("READMEを確認して"),
                r1.assistant_message,
                ChatMessage.from_tool_results(
                    [
                        ToolResult(name="read_file", result={"lines": 10}, call_id="call_abc"),
                        ToolResult(name="read_file", result=None, call_id="call_1"),
                    ]
                ),
            ],
            config=GenerationConfig(
                system_instruction="",
                response_mime_type="application/json",
            ),
        )
        second_kwargs = mock_sdk.chat.completions.create.call_args_list[1].kwargs
        assert second_kwargs["response_format"] == {"type": "json_object"}
        assert "tools" not in second_kwargs
        sent_msgs = second_kwargs["messages"]
        assert sent_msgs[0] == {"role": "user", "content": "READMEを確認して"}
        assert sent_msgs[1]["role"] == "assistant"
        assert sent_msgs[1]["content"] is None
        assert len(sent_msgs[1]["tool_calls"]) == 2
        assert sent_msgs[2] == {
            "role": "tool",
            "tool_call_id": "call_abc",
            "content": '{"lines": 10}',
        }
        assert sent_msgs[3] == {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "",
        }
        assert r2.text == '{"ok": true}'


def test_openai_client_malformed_tool_arguments_and_agent_recovery():
    """
    壊れた JSON 文字列または非 dict JSON が返された際、例外を投げずに ToolCall.parse_error を設定し、
    ChatAgent のループ内で [ERROR] ツール結果を返却して再試行成功まで完結できること
    """
    executed: list[str] = []

    def echo_tool(message: str) -> str:
        """
        メッセージを返します。

        Args:
            message: 出力する文字列。
        """
        executed.append(message)
        return f"echo:{message}"

    with patch("openai.OpenAI") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk

        bad_json_resp = _make_openai_response(
            content=None,
            tool_calls=[
                SimpleNamespace(
                    id="call_bad_json",
                    function=SimpleNamespace(
                        name="echo_tool",
                        arguments='{"message": "unterminated',
                    ),
                ),
                SimpleNamespace(
                    id="call_non_dict",
                    function=SimpleNamespace(
                        name="echo_tool",
                        arguments='["not", "an", "object"]',
                    ),
                ),
            ],
        )
        fixed_resp = _make_openai_response(
            content=None,
            tool_calls=[
                SimpleNamespace(
                    id="call_fixed",
                    function=SimpleNamespace(
                        name="echo_tool",
                        arguments=json.dumps({"message": "recovered"}),
                    ),
                ),
            ],
        )
        final_resp = _make_openai_response(content="再試行して完了しました。")
        mock_sdk.chat.completions.create.side_effect = [
            bad_json_resp,
            fixed_resp,
            final_resp,
        ]

        client = OpenAICompatClient(model_name="qwen3-coder")
        agent = ChatAgent(client=client, tools=[echo_tool])
        res = agent.process_prompt("テストを実行して", on_log_append=lambda *_: None)

        assert res.aborted is False
        assert res.response_text == "再試行して完了しました。"
        assert executed == ["recovered"]
        assert res.turn.tool_call_count == 1

        # 2回目のAPI呼び出し時の messages には正規化済み assistant.tool_calls と 2件の [ERROR] tool メッセージが含まれること
        second_msgs = mock_sdk.chat.completions.create.call_args_list[1].kwargs["messages"]
        tool_msgs = [m for m in second_msgs if m["role"] == "tool"]
        assert len(tool_msgs) == 2
        assert tool_msgs[0]["tool_call_id"] == "call_bad_json"
        assert "[ERROR]" in tool_msgs[0]["content"]
        assert tool_msgs[1]["tool_call_id"] == "call_non_dict"
        assert "[ERROR]" in tool_msgs[1]["content"]


def test_openai_client_retry_classification_and_retry_execution():
    """
    1. openai 例外（429 / Timeout / ConnectionError / 500 / 503）はリトライ対象、
       400 / 401 / 404 等のクライアントエラーは非リトライ対象として正しく判定されること
    2. generate() が一時エラー時に警告コールバックを呼び出してリトライ回復し、
       401 等の非リトライエラーではリトライせず即座に送出すること
    """
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")

    err_429 = openai.RateLimitError("rate limited", response=_make_httpx_response(429), body=None)
    err_timeout = openai.APITimeoutError(request=req)
    err_conn = openai.APIConnectionError(request=req)
    err_500 = openai.InternalServerError("server error", response=_make_httpx_response(500), body=None)
    err_503 = openai.APIStatusError("unavailable", response=_make_httpx_response(503), body=None)
    err_400 = openai.BadRequestError("bad request", response=_make_httpx_response(400), body=None)
    err_401 = openai.AuthenticationError("unauthorized", response=_make_httpx_response(401), body=None)
    err_404 = openai.NotFoundError("not found", response=_make_httpx_response(404), body=None)

    assert OpenAICompatClient.is_retryable_error(err_429) is True
    assert OpenAICompatClient.is_retryable_error(err_timeout) is True
    assert OpenAICompatClient.is_retryable_error(err_conn) is True
    assert OpenAICompatClient.is_retryable_error(err_500) is True
    assert OpenAICompatClient.is_retryable_error(err_503) is True
    assert OpenAICompatClient.is_retryable_error(err_400) is False
    assert OpenAICompatClient.is_retryable_error(err_401) is False
    assert OpenAICompatClient.is_retryable_error(err_404) is False

    with patch("openai.OpenAI") as mock_sdk_cls, patch("time.sleep"):
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        client = OpenAICompatClient(model_name="gpt-4o")

        ok_resp = _make_openai_response(content="リトライ成功")
        mock_sdk.chat.completions.create.side_effect = [err_429, ok_resp]

        warnings: list[str] = []
        res = client.generate(
            [ChatMessage.user("hello")],
            on_retry_warning=warnings.append,
        )
        assert res.text == "リトライ成功"
        assert len(warnings) == 1
        assert "サーバー混雑または通信エラーを検知しました" in warnings[0]

        # 401 はリトライせず1回で即送出されること
        mock_sdk.chat.completions.create.reset_mock()
        mock_sdk.chat.completions.create.side_effect = err_401
        with pytest.raises(openai.AuthenticationError):
            client.generate([ChatMessage.user("hello")])
        assert mock_sdk.chat.completions.create.call_count == 1
