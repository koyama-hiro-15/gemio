import base64
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

try:
    import httpx2 as httpx
except ImportError:
    import httpx
import openai
import pytest

from gemio.core.agent import ChatAgent
from gemio.core.llm_client import (
    LLMClient,
    TokenUsageTracker,
    is_loopback_base_url,
    validate_base_url,
)
from gemio.core.llm_types import (
    ChatMessage,
    GenerationConfig,
    MediaAttachment,
    TokenUsage,
    ToolCall,
    ToolResult,
)
from gemio.core.openai_client import (
    DEFAULT_DUMMY_OPENAI_API_KEY,
    DEFAULT_OPENAI_MODELS_TIMEOUT,
    DEFAULT_OPENAI_TIMEOUT,
    OpenAICompatClient,
)
from gemio.core.tools import attach_explicit_tool_schema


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
    4. supports_thinking / count_tokens の既定動作と、GET /models 未取得時のフォールバック挙動
       （フォールバックは現在選択中モデル 1 件・キャッシュ未更新）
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
        assert client.get_cached_models() is None

        # モック SDK の models.list は空結果のためフォールバック（キャッシュは未更新のまま）となる
        catalog = client.list_available_models()
        assert len(catalog) == 1
        assert catalog[0].model_id == "default"
        assert catalog[0].description == "OpenAI 互換モデル"
        assert catalog[0].is_dynamic is False
        assert client.get_cached_models() is None
        mock_sdk.models.list.assert_called_once_with(
            timeout=DEFAULT_OPENAI_MODELS_TIMEOUT
        )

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


def test_openai_client_to_openai_messages_converts_attachments_and_keeps_string_content():
    """
    _to_openai_messages() が添付なし user メッセージでは従来通り文字列 content を維持し、
    添付ありでは text / image_url / file のパート配列へ変換すること
    （PDF の filename は basename のみで物理パスを含まない）
    """
    image = MediaAttachment(
        mime_type="image/png",
        data=b"IMG",
        display_name="/home/user/secret/screen.png",
    )
    pdf = MediaAttachment(
        mime_type="application/pdf",
        data=b"PDF",
        display_name=r"C:\Users\dev\docs\spec.pdf",
    )

    # 添付なしは従来通り文字列 content（既存互換）
    plain = OpenAICompatClient._to_openai_messages([ChatMessage.user("hello")])
    assert plain == [{"role": "user", "content": "hello"}]

    converted = OpenAICompatClient._to_openai_messages(
        [
            ChatMessage.user("画像と仕様書を確認して", attachments=[image, pdf]),
            ChatMessage.user("", attachments=[image]),
        ]
    )
    assert len(converted) == 2

    parts = converted[0]["content"]
    assert isinstance(parts, list)
    assert len(parts) == 3
    assert parts[0] == {"type": "text", "text": "画像と仕様書を確認して"}

    expected_image = base64.b64encode(b"IMG").decode("ascii")
    assert parts[1] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{expected_image}"},
    }

    expected_pdf = base64.b64encode(b"PDF").decode("ascii")
    assert parts[2] == {
        "type": "file",
        "file": {
            "filename": "spec.pdf",
            "file_data": f"data:application/pdf;base64,{expected_pdf}",
        },
    }

    # 本文空＋添付のみではテキストパートを付けない
    only_media = converted[1]["content"]
    assert isinstance(only_media, list)
    assert len(only_media) == 1
    assert only_media[0]["type"] == "image_url"

    # ペイロード全体にローカル物理パスが含まれないこと
    serialized = json.dumps(converted, ensure_ascii=False)
    assert "/home/user" not in serialized
    assert "C:\\\\Users" not in serialized
    assert "spec.pdf" in serialized


def test_openai_client_to_openai_messages_rejects_unsupported_attachment_mime():
    """未対応 MIME の添付が混入した場合はサイレント無視せず ValueError を送出すること"""
    unsupported = MediaAttachment(
        mime_type="audio/mpeg",
        data=b"abc",
        display_name="voice.mp3",
    )
    with pytest.raises(ValueError, match="未対応"):
        OpenAICompatClient._to_openai_messages(
            [ChatMessage.user("音声を確認して", attachments=[unsupported])]
        )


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


def test_openai_client_preserves_provider_extra_fields_roundtrip_without_side_effects():
    """
    1. OpenAI SDK 実モデル (ChatCompletionMessage.model_validate) の model_extra に含まれる
       extra_content (Gemini thought_signature 等)・reasoning_details・reasoning_content が
       provider_payload に保存され、次ターンの Chat Completions リクエストへそのまま往復復元されること
    2. 並列 tool_calls の一部のみに extra_content がある場合でもインデックス対応が保たれること
    3. tool_calls を伴わない通常応答の message_extra も保持・復元されること
    4. 拡張フィールドを含まない通常の OpenAI 応答では provider_name / provider_payload が None のままであること
    """
    from openai.types.chat.chat_completion_message import ChatCompletionMessage

    def get_current_date() -> str:
        """現在の日付を取得します。"""
        return "2026-12-09"

    def get_current_time() -> str:
        """現在の時刻を取得します。"""
        return "12:00:00"

    sdk_tool_msg = ChatCompletionMessage.model_validate(
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "日付と時刻を確認する。",
            "reasoning_details": [{"type": "reasoning.encrypted", "data": "ENC_1"}],
            "tool_calls": [
                {
                    "id": "function-call-1",
                    "type": "function",
                    "function": {"name": "get_current_date", "arguments": "{}"},
                    "extra_content": {"google": {"thought_signature": "SIG_PARALLEL_0"}},
                },
                {
                    "id": "function-call-2",
                    "type": "function",
                    "function": {"name": "get_current_time", "arguments": ""},
                },
            ],
        }
    )
    sdk_text_with_extra = ChatCompletionMessage.model_validate(
        {
            "role": "assistant",
            "content": "2026-12-09 12:00:00 です。",
            "extra_content": {"google": {"thought_signature": "SIG_TEXT_FINAL"}},
        }
    )
    sdk_plain_text = ChatCompletionMessage.model_validate(
        {
            "role": "assistant",
            "content": "了解しました。",
        }
    )

    with patch("openai.OpenAI") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.chat.completions.create.side_effect = [
            SimpleNamespace(choices=[SimpleNamespace(message=sdk_tool_msg)], usage=None),
            SimpleNamespace(choices=[SimpleNamespace(message=sdk_text_with_extra)], usage=None),
            SimpleNamespace(choices=[SimpleNamespace(message=sdk_plain_text)], usage=None),
        ]

        client = OpenAICompatClient(
            model_name="gemini-3-flash-preview",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        )
        agent = ChatAgent(client=client, tools=[get_current_date, get_current_time])

        # ターン1: ツール呼び出し -> 結果送信 -> テキスト応答 (extra_content付き)
        res1 = agent.process_prompt("今日の日時を教えて", on_log_append=lambda *_: None)
        assert res1.aborted is False
        assert res1.response_text == "2026-12-09 12:00:00 です。"

        # 2回目リクエスト（ツール結果返却ターン）に extra_content / reasoning_details / reasoning_content が復元されていること
        second_msgs = mock_sdk.chat.completions.create.call_args_list[1].kwargs["messages"]
        asst_tool_msg = next(m for m in second_msgs if m["role"] == "assistant")
        assert asst_tool_msg["reasoning_content"] == "日付と時刻を確認する。"
        assert asst_tool_msg["reasoning_details"] == [
            {"type": "reasoning.encrypted", "data": "ENC_1"}
        ]
        assert asst_tool_msg["tool_calls"][0]["extra_content"] == {
            "google": {"thought_signature": "SIG_PARALLEL_0"}
        }
        assert "extra_content" not in asst_tool_msg["tool_calls"][1]
        assert asst_tool_msg["tool_calls"][1]["function"]["arguments"] == "{}"

        # ターン2: 前ターンの通常応答 (extra_content付き) も保持されて送信されること
        res2 = agent.process_prompt("ありがとう", on_log_append=lambda *_: None)
        assert res2.response_text == "了解しました。"

        third_msgs = mock_sdk.chat.completions.create.call_args_list[2].kwargs["messages"]
        prev_final_asst = [m for m in third_msgs if m["role"] == "assistant"][-1]
        assert prev_final_asst["content"] == "2026-12-09 12:00:00 です。"
        assert prev_final_asst["extra_content"] == {
            "google": {"thought_signature": "SIG_TEXT_FINAL"}
        }

        # 拡張フィールドを含まない通常応答では provider_name / provider_payload が None のまま
        plain_stored_msg = res2.turn.contents[-1]
        assert plain_stored_msg.role == "assistant"
        # process_prompt 末尾は ChatMessage.assistant(response_text) だが _from_openai_response 直接確認も実施
        direct_plain = OpenAICompatClient._from_openai_response(
            SimpleNamespace(choices=[SimpleNamespace(message=sdk_plain_text)], usage=None)
        )
        assert direct_plain.assistant_message is not None
        assert direct_plain.assistant_message.provider_name is None
        assert direct_plain.assistant_message.provider_payload is None


def test_openai_client_key_name_resolution_priority_and_no_fallback(monkeypatch):
    """
    1. key_name 指定時（小文字・前後空白含む）に GEMIO_API_KEY_<大文字> が参照され、
       client.key_name / client.api_key_env が正しく設定されること
    2. 明示 api_key が key_name より優先されること
    3. key_name 対応の環境変数が未設定/空のとき、OPENAI_API_KEY が設定されていても
       フォールバックせず ValueError となること
    4. 解決した API キーの生値がインスタンス属性に保持されないこと
    """
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", "sk-or-v1-secret-value")

    # 1. key_name による解決（小文字・前後空白の正規化）
    with patch("openai.OpenAI") as mock_sdk_cls:
        client = OpenAICompatClient(
            model_name="anthropic/claude-3.7-sonnet",
            base_url="https://openrouter.ai/api/v1",
            key_name="  openrouter  ",
        )
        mock_sdk_cls.assert_called_once_with(
            api_key="sk-or-v1-secret-value",
            base_url="https://openrouter.ai/api/v1",
            timeout=DEFAULT_OPENAI_TIMEOUT,
            max_retries=0,
        )
        assert client.key_name == "OPENROUTER"
        assert client.api_key_env == "GEMIO_API_KEY_OPENROUTER"
        # 解決した API キーの生値は属性として保持しないこと
        assert not hasattr(client, "api_key")
        assert "sk-or-v1-secret-value" not in repr(vars(client))

    # 2. 明示 api_key が key_name より優先されること
    with patch("openai.OpenAI") as mock_sdk_cls:
        client = OpenAICompatClient(
            model_name="gpt-4o",
            api_key="  explicit-key  ",
            key_name="openrouter",
        )
        mock_sdk_cls.assert_called_once_with(
            api_key="explicit-key",
            base_url=None,
            timeout=DEFAULT_OPENAI_TIMEOUT,
            max_retries=0,
        )
        assert client.key_name == "OPENROUTER"
        assert client.api_key_env == "GEMIO_API_KEY_OPENROUTER"

    # 3. 未設定時は OPENAI_API_KEY があってもフォールバックしないこと
    monkeypatch.setenv("OPENAI_API_KEY", "env-key-must-not-be-used")
    monkeypatch.delenv("GEMIO_API_KEY_MISSING", raising=False)
    with patch("openai.OpenAI") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            OpenAICompatClient(model_name="gpt-4o", key_name="missing")
        message = str(exc_info.value)
        assert "GEMIO_API_KEY_MISSING" in message
        assert "env-key-must-not-be-used" not in message
        mock_sdk_cls.assert_not_called()

    # 空文字設定時も同様にフォールバックしないこと
    monkeypatch.setenv("GEMIO_API_KEY_EMPTYKEY", "   ")
    with patch("openai.OpenAI") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            OpenAICompatClient(model_name="gpt-4o", key_name="emptykey")
        assert "GEMIO_API_KEY_EMPTYKEY" in str(exc_info.value)
        mock_sdk_cls.assert_not_called()

    # 4. key_name 未指定時は従来通り OPENAI_API_KEY -> ダミーキー
    with patch("openai.OpenAI") as mock_sdk_cls:
        client = OpenAICompatClient(model_name="gpt-4o")
        mock_sdk_cls.assert_called_once_with(
            api_key="env-key-must-not-be-used",
            base_url=None,
            timeout=DEFAULT_OPENAI_TIMEOUT,
            max_retries=0,
        )
        assert client.key_name is None
        assert client.api_key_env is None


@pytest.mark.parametrize(
    "bad_key_name",
    [
        "",
        "   ",
        "open-router",
        "a" * 33,
        "open!router",
        "sk-proj-abc123",
        "gemio api key",
    ],
)
def test_openai_client_invalid_key_name_raises_without_echo(monkeypatch, bad_key_name):
    """形式不正な key_name は ValueError となり、エラーメッセージに入力生値が含まれないこと"""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with patch("openai.OpenAI") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            OpenAICompatClient(model_name="gpt-4o", key_name=bad_key_name)
        message = str(exc_info.value)
        stripped = bad_key_name.strip()
        if stripped:
            assert stripped not in message
        mock_sdk_cls.assert_not_called()


def test_openai_client_key_name_with_gemio_prefix_is_rejected_with_guidance(monkeypatch):
    """GEMIO_API_KEY_ プレフィックスを重複指定した場合は専用案内エラーとなること"""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with patch("openai.OpenAI") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            OpenAICompatClient(model_name="gpt-4o", key_name="GEMIO_API_KEY_OPENROUTER")
        message = str(exc_info.value)
        assert "GEMIO_API_KEY_" in message
        assert "除いた" in message
        # 入力された生文字列（フル環境変数名）はエコーバックしないこと
        assert "GEMIO_API_KEY_OPENROUTER" not in message
        mock_sdk_cls.assert_not_called()


def test_validate_base_url_and_is_loopback_base_url_helpers():
    """validate_base_url / is_loopback_base_url の許可・拒否判定と非エコーバックを検証する"""
    assert validate_base_url(None) is None
    assert validate_base_url("   ") is None
    assert (
        validate_base_url("https://openrouter.ai/api/v1")
        == "https://openrouter.ai/api/v1"
    )
    assert (
        validate_base_url("  http://localhost:11434/v1  ")
        == "http://localhost:11434/v1"
    )
    assert validate_base_url("HTTPS://Example.COM/v1") == "HTTPS://Example.COM/v1"

    with pytest.raises(ValueError):
        validate_base_url(123)  # type: ignore[arg-type]

    # スキーム・ホスト名の不正は拒否されること
    for bad_url in (
        "file:///etc/passwd",
        "ftp://example.com/v1",
        "https://",
        "not-a-url",
    ):
        with pytest.raises(ValueError):
            validate_base_url(bad_url)

    # 資格情報・クエリ・フラグメントを含む URL は拒否され、生値がエラー文に露出しないこと
    for bad_url in (
        "https://user:pass@host/v1",
        "https://host/v1?api_key=secret",
        "https://host/v1#fragment",
    ):
        with pytest.raises(ValueError) as exc_info:
            validate_base_url(bad_url)
        message = str(exc_info.value)
        assert bad_url not in message
        assert "pass" not in message
        assert "secret" not in message

    assert is_loopback_base_url("http://localhost:11434/v1") is True
    assert is_loopback_base_url("http://127.0.0.1:8080/v1") is True
    assert is_loopback_base_url("http://[::1]:8080/v1") is True
    assert is_loopback_base_url("https://openrouter.ai/api/v1") is False
    assert is_loopback_base_url("http://192.168.1.10:8080/v1") is False
    assert is_loopback_base_url("not-a-url") is False


def test_openai_client_rejects_unsafe_base_url_without_echo(monkeypatch):
    """OpenAICompatClient が安全でない base_url（引数・環境変数由来）を拒否し、生値を露出しないこと"""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    with patch("openai.OpenAI") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            OpenAICompatClient(
                model_name="gpt-4o",
                base_url="https://user:pass@evil.example/v1",
            )
        message = str(exc_info.value)
        assert "pass" not in message
        assert "evil.example" not in message
        mock_sdk_cls.assert_not_called()

    monkeypatch.setenv("OPENAI_BASE_URL", "https://host/v1?api_key=secret")
    with patch("openai.OpenAI") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            OpenAICompatClient(model_name="gpt-4o")
        message = str(exc_info.value)
        assert "secret" not in message
        mock_sdk_cls.assert_not_called()


def test_openai_client_reasoning_effort_from_thinking_level():
    """
    _to_openai_kwargs() が thinking_level を reasoning_effort へ変換し、
    auto 時はキー自体を送信せず、none 〜 max はそのまま送信し、
    不正値・数値文字列は防御的に ValueError となること
    """
    messages = [ChatMessage.user("hello")]

    # config 未指定 / auto 時は reasoning_effort キー自体を送らない
    assert "reasoning_effort" not in OpenAICompatClient._to_openai_kwargs(
        messages, None, model="gpt-4o"
    )
    assert "reasoning_effort" not in OpenAICompatClient._to_openai_kwargs(
        messages, GenerationConfig(), model="gpt-4o"
    )
    assert "reasoning_effort" not in OpenAICompatClient._to_openai_kwargs(
        messages, GenerationConfig(thinking_level="  AUTO  "), model="gpt-4o"
    )

    # none 〜 max はそのまま reasoning_effort として送信される
    for level in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
        kwargs = OpenAICompatClient._to_openai_kwargs(
            messages,
            GenerationConfig(thinking_level=level),
            model="gpt-4o",
        )
        assert kwargs["reasoning_effort"] == level

    # 前後空白・大文字は正規化される
    kwargs_norm = OpenAICompatClient._to_openai_kwargs(
        messages,
        GenerationConfig(thinking_level="  HIGH  "),
        model="gpt-4o",
    )
    assert kwargs_norm["reasoning_effort"] == "high"

    # 不正値・数値文字列は防御的に ValueError
    for bad in ("turbo", "1024"):
        with pytest.raises(ValueError, match="指定可能な値"):
            OpenAICompatClient._to_openai_kwargs(
                messages,
                GenerationConfig(thinking_level=bad),
                model="gpt-4o",
            )


def test_openai_client_bad_request_error_is_raised_immediately_without_retry():
    """
    明示 thinking_level 指定時に 400 BadRequestError が返った場合、
    リトライ・フォールバックせず即座に送出されること
    """
    err_400 = openai.BadRequestError(
        "reasoning_effort is not supported for this model",
        response=_make_httpx_response(400),
        body=None,
    )

    with patch("openai.OpenAI") as mock_sdk_cls, patch("time.sleep") as mock_sleep:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.chat.completions.create.side_effect = err_400

        client = OpenAICompatClient(model_name="gpt-4o")
        warnings: list[str] = []
        with pytest.raises(openai.BadRequestError):
            client.generate(
                [ChatMessage.user("hello")],
                config=GenerationConfig(thinking_level="high"),
                on_retry_warning=warnings.append,
            )

        assert mock_sdk.chat.completions.create.call_count == 1
        assert warnings == []
        mock_sleep.assert_not_called()
        sent_kwargs = mock_sdk.chat.completions.create.call_args.kwargs
        assert sent_kwargs["reasoning_effort"] == "high"


def test_openai_client_to_openai_kwargs_maps_seven_sampling_params():
    """
    _to_openai_kwargs() が 7 パラメータを仕様通り変換し
    （max_output_tokens -> max_tokens、top_k -> extra_body、他 5 項目は同名キー）、
    未指定（None）時は各キーおよび extra_body 自体が付与されないこと
    """
    messages = [ChatMessage.user("hello")]

    kwargs = OpenAICompatClient._to_openai_kwargs(
        messages,
        GenerationConfig(
            temperature=0.6,
            top_p=0.95,
            top_k=20,
            max_output_tokens=8192,
            presence_penalty=0.4,
            frequency_penalty=-0.5,
            seed=42,
        ),
        model="qwen2.5-coder:14b",
    )
    assert kwargs["temperature"] == 0.6
    assert kwargs["top_p"] == 0.95
    assert kwargs["max_tokens"] == 8192
    assert kwargs["presence_penalty"] == 0.4
    assert kwargs["frequency_penalty"] == -0.5
    assert kwargs["seed"] == 42
    assert kwargs["extra_body"] == {"top_k": 20}
    assert "max_output_tokens" not in kwargs

    kwargs_none = OpenAICompatClient._to_openai_kwargs(
        messages,
        GenerationConfig(),
        model="qwen2.5-coder:14b",
    )
    for key in (
        "temperature",
        "top_p",
        "max_tokens",
        "presence_penalty",
        "frequency_penalty",
        "seed",
        "extra_body",
    ):
        assert key not in kwargs_none


def test_openai_client_sampling_param_400_error_does_not_fallback():
    """
    サンプリングパラメータ（top_k 等）起因の 400 エラー時に自動フォールバックせず、
    リトライも行わず SDK 呼び出し 1 回で即座に送出されること
    """
    err_400 = openai.BadRequestError(
        "top_k is not supported for this model",
        response=_make_httpx_response(400),
        body=None,
    )

    with patch("openai.OpenAI") as mock_sdk_cls, patch("time.sleep") as mock_sleep:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.chat.completions.create.side_effect = err_400

        client = OpenAICompatClient(model_name="qwen2.5-coder:14b")
        warnings: list[str] = []
        with pytest.raises(openai.BadRequestError):
            client.generate(
                [ChatMessage.user("hello")],
                config=GenerationConfig(top_k=20, temperature=0.6),
                on_retry_warning=warnings.append,
            )

        assert mock_sdk.chat.completions.create.call_count == 1
        assert warnings == []
        mock_sleep.assert_not_called()
        sent_kwargs = mock_sdk.chat.completions.create.call_args.kwargs
        assert sent_kwargs["extra_body"] == {"top_k": 20}
        assert sent_kwargs["temperature"] == 0.6


# =========================================================================
# #027 Stage 1: GET /models 動的取得・独自拡張フィールド・キャッシュ・フォールバック
# =========================================================================


def _make_models_request() -> httpx.Request:
    return httpx.Request("GET", "https://api.openai.com/v1/models")


def _make_models_error_response(status_code: int) -> httpx.Response:
    return httpx.Response(status_code, request=_make_models_request())


def test_openai_client_list_available_models_sorts_dedupes_and_caches():
    """
    1. models.list() が短タイムアウト（DEFAULT_OPENAI_MODELS_TIMEOUT）付きで呼ばれること
    2. model_id 昇順（大文字小文字を無視し同値時は元の表記で比較）でソートされること
    3. 空 ID・非文字列 ID はスキップされ、重複 ID は先勝ちで排除されること
    4. owned_by が description に反映され、supports_thinking=False / supported_actions=() /
       is_dynamic=True となること
    5. 取得後の再呼び出しは再通信せずキャッシュを返し、force_refresh=True で再取得すること
    6. get_cached_models() がコピーを返し、get_cached_model_info() / get_model_info() が
       キャッシュを参照し models.retrieve を一切呼ばないこと
    """
    raw_models = [
        SimpleNamespace(id="zeta-model", owned_by="zeta-inc"),
        SimpleNamespace(id="  Alpha-Model  ", owned_by="acme"),
        SimpleNamespace(id="   ", owned_by="empty"),
        SimpleNamespace(id=None, owned_by="none"),
        SimpleNamespace(id=123, owned_by="number"),
        SimpleNamespace(id="alpha-model", owned_by="lower-alpha"),
        SimpleNamespace(id="beta-model", owned_by="beta-inc"),
        SimpleNamespace(id="beta-model", owned_by="duplicate-ignored"),
    ]

    with patch("openai.OpenAI") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.models.list.return_value = raw_models

        client = OpenAICompatClient(model_name="beta-model")
        assert client.get_cached_models() is None

        models = client.list_available_models()
        assert [m.model_id for m in models] == [
            "Alpha-Model",
            "alpha-model",
            "beta-model",
            "zeta-model",
        ]
        # 重複 ID は先勝ち（先に現れた owned_by が維持される）
        beta = next(m for m in models if m.model_id == "beta-model")
        assert beta.description == "beta-inc"
        assert all(m.is_dynamic is True for m in models)
        assert all(m.supports_thinking is False for m in models)
        assert all(m.supported_actions == () for m in models)
        # display_name は独自拡張 name がないため空
        assert all(m.display_name == "" for m in models)

        mock_sdk.models.list.assert_called_once_with(
            timeout=DEFAULT_OPENAI_MODELS_TIMEOUT
        )
        mock_sdk.models.retrieve.assert_not_called()

        # 2回目（force_refresh=False）は再通信せずキャッシュのコピーを返す
        cached = client.list_available_models()
        assert [m.model_id for m in cached] == [m.model_id for m in models]
        assert mock_sdk.models.list.call_count == 1

        # get_cached_models() はコピーを返し、外部からの変更がキャッシュへ影響しないこと
        snapshot = client.get_cached_models()
        assert snapshot is not None
        snapshot.clear()
        assert len(client.get_cached_models() or []) == 4

        # キャッシュ済みメタデータの参照（通信なし）
        current_info = client.get_cached_model_info()
        assert current_info is not None and current_info.model_id == "beta-model"
        assert client.get_cached_model_info("zeta-model").description == "zeta-inc"
        assert client.get_cached_model_info("unknown-model") is None
        via_get = client.get_model_info("alpha-model")
        assert via_get is not None and via_get.model_id == "alpha-model"
        assert client.get_model_info("unknown-model") is None
        assert mock_sdk.models.list.call_count == 1
        mock_sdk.models.retrieve.assert_not_called()

        # force_refresh=True で再取得し、キャッシュが差し替わること
        mock_sdk.models.list.return_value = [
            SimpleNamespace(id="model-new", owned_by="new-owner")
        ]
        refreshed = client.list_available_models(force_refresh=True)
        assert [m.model_id for m in refreshed] == ["model-new"]
        assert mock_sdk.models.list.call_count == 2
        assert [m.model_id for m in (client.get_cached_models() or [])] == [
            "model-new"
        ]

        # get_model_info(force_refresh=True) も GET /models 再取得のみで models.retrieve を呼ばない
        mock_sdk.models.list.return_value = [
            SimpleNamespace(id="model-newer", owned_by="newer-owner")
        ]
        info = client.get_model_info("model-newer", force_refresh=True)
        assert info is not None and info.model_id == "model-newer"
        assert mock_sdk.models.list.call_count == 3
        mock_sdk.models.retrieve.assert_not_called()


def test_openai_client_model_info_from_openai_maps_display_name_and_real_sdk_model():
    """
    1. 独自拡張 name が model_id と異なる場合のみ display_name に採用され、同一または不正型は "" となること
    2. 実 SDK の Model オブジェクト（model_extra に独自拡張を保持）からも正しく変換できること
    3. MagicMock 等の不正属性は安全に無視され例外を送出しないこと
    """
    from openai.types.model import Model as OpenAIModel

    info_named = OpenAICompatClient._model_info_from_openai(
        SimpleNamespace(id="gpt-4o", owned_by="openai", name="GPT-4o")
    )
    assert info_named is not None
    assert info_named.display_name == "GPT-4o"
    assert info_named.description == "openai"

    # name が model_id と同一なら display_name は空
    info_same = OpenAICompatClient._model_info_from_openai(
        SimpleNamespace(id="gpt-4o", owned_by="openai", name=" gpt-4o ")
    )
    assert info_same is not None
    assert info_same.display_name == ""

    # name / owned_by が不正型・欠損なら空文字
    info_invalid = OpenAICompatClient._model_info_from_openai(
        SimpleNamespace(id="local-model", owned_by=None, name=12345)
    )
    assert info_invalid is not None
    assert info_invalid.display_name == ""
    assert info_invalid.description == ""

    # model_id が空・非文字列・要素自体が None の場合は None
    assert OpenAICompatClient._model_info_from_openai(SimpleNamespace(id="   ")) is None
    assert OpenAICompatClient._model_info_from_openai(SimpleNamespace(id=None)) is None
    assert OpenAICompatClient._model_info_from_openai(SimpleNamespace(id=42)) is None
    assert OpenAICompatClient._model_info_from_openai(None) is None

    # 実 SDK Model オブジェクト（独自拡張は model_extra に格納される）
    sdk_model = OpenAIModel.model_validate(
        {
            "id": "gpt-4o",
            "object": "model",
            "created": 1700000000,
            "owned_by": "openai",
            "name": "GPT-4o (OpenAI)",
            "context_length": 128000,
            "top_provider": {"max_completion_tokens": 16384},
        }
    )
    sdk_info = OpenAICompatClient._model_info_from_openai(sdk_model)
    assert sdk_info is not None
    assert sdk_info.model_id == "gpt-4o"
    assert sdk_info.display_name == "GPT-4o (OpenAI)"
    assert sdk_info.description == "openai"
    assert sdk_info.input_token_limit == 128000
    assert sdk_info.output_token_limit == 16384
    assert sdk_info.is_dynamic is True

    # MagicMock の属性は型検査で安全に無視されること
    mock_model = MagicMock()
    mock_model.id = "mock-model"
    mock_info = OpenAICompatClient._model_info_from_openai(mock_model)
    assert mock_info is not None
    assert mock_info.model_id == "mock-model"
    assert mock_info.display_name == ""
    assert mock_info.description == ""
    assert mock_info.input_token_limit is None
    assert mock_info.output_token_limit is None


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"context_length": 131072}, 131072),
        ({"max_model_len": 65536}, 65536),
        ({"context_window": 32768}, 32768),
        ({"input_token_limit": 8192}, 8192),
        (
            {
                "context_length": 131072,
                "max_model_len": 65536,
                "context_window": 32768,
                "input_token_limit": 8192,
            },
            131072,
        ),
        (
            {"max_model_len": 65536, "context_window": 32768, "input_token_limit": 8192},
            65536,
        ),
        (
            {"context_length": None, "max_model_len": "65536", "context_window": 32768},
            32768,
        ),
        # bool / 0 / 負数 / 非 int は無視される
        ({"context_length": True, "max_model_len": 0, "context_window": -1}, None),
        ({"context_length": 128000.0, "max_model_len": "128000"}, None),
    ],
)
def test_openai_client_model_info_from_openai_input_token_limit_priority(extra, expected):
    """入力トークン上限が context_length -> max_model_len -> context_window -> input_token_limit の優先順で取得されること"""
    info = OpenAICompatClient._model_info_from_openai(
        SimpleNamespace(id="limit-model", owned_by="owner", **extra)
    )
    assert info is not None
    assert info.input_token_limit == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (SimpleNamespace(id="m", max_output_tokens=16384), 16384),
        (SimpleNamespace(id="m", max_completion_tokens=8192), 8192),
        (SimpleNamespace(id="m", output_token_limit=1024), 1024),
        (
            SimpleNamespace(id="m", max_output_tokens=16384, max_completion_tokens=8192),
            16384,
        ),
        (
            SimpleNamespace(id="m", max_completion_tokens=8192, output_token_limit=1024),
            8192,
        ),
        # top_provider が dict の場合のネスト拡張
        (
            SimpleNamespace(
                id="m",
                max_output_tokens=None,
                top_provider={"max_completion_tokens": 4096},
            ),
            4096,
        ),
        # top_provider が属性オブジェクトの場合のネスト拡張
        (
            SimpleNamespace(
                id="m",
                top_provider=SimpleNamespace(max_completion_tokens=2048),
            ),
            2048,
        ),
        # max_output_tokens が不正値なら top_provider へフォールバックする
        (
            SimpleNamespace(
                id="m",
                max_output_tokens=0,
                top_provider={"max_completion_tokens": 4096},
            ),
            4096,
        ),
        # 不正型・欠損は無視される
        (
            SimpleNamespace(
                id="m",
                max_output_tokens=True,
                max_completion_tokens="8192",
                top_provider={"max_completion_tokens": -1},
                output_token_limit=None,
            ),
            None,
        ),
    ],
)
def test_openai_client_model_info_from_openai_output_token_limit_priority(raw, expected):
    """
    出力トークン上限が max_output_tokens -> max_completion_tokens ->
    top_provider.max_completion_tokens -> output_token_limit の優先順で取得され、
    不正型・欠損・bool は無視されること
    """
    info = OpenAICompatClient._model_info_from_openai(raw)
    assert info is not None
    assert info.output_token_limit == expected


def test_openai_client_list_available_models_falls_back_without_timeout_kwarg():
    """timeout キーワード未対応のモック等では引数なしの models.list() へフォールバックすること"""
    calls: list[dict[str, Any]] = []

    def fake_list(**kwargs: Any) -> list[Any]:
        calls.append(kwargs)
        if kwargs:
            raise TypeError("list() got an unexpected keyword argument 'timeout'")
        return [SimpleNamespace(id="model-a", owned_by="owner-a")]

    with patch("openai.OpenAI") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.models.list.side_effect = fake_list

        client = OpenAICompatClient(model_name="model-a")
        models = client.list_available_models()

        assert calls == [{"timeout": DEFAULT_OPENAI_MODELS_TIMEOUT}, {}]
        assert [m.model_id for m in models] == ["model-a"]
        assert models[0].description == "owner-a"
        assert client.get_cached_models() is not None


@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: openai.NotFoundError(
            "not found", response=_make_models_error_response(404), body=None
        ),
        lambda: openai.PermissionDeniedError(
            "forbidden", response=_make_models_error_response(403), body=None
        ),
        lambda: openai.AuthenticationError(
            "unauthorized", response=_make_models_error_response(401), body=None
        ),
        lambda: openai.InternalServerError(
            "server error", response=_make_models_error_response(500), body=None
        ),
        lambda: openai.APITimeoutError(request=_make_models_request()),
        lambda: openai.APIConnectionError(request=_make_models_request()),
    ],
)
def test_openai_client_list_available_models_fallback_on_api_errors(error_factory):
    """
    GET /models がエラー（404 / 403 / 401 / 500 / タイムアウト / 接続失敗）の場合、
    例外を送出せず現在選択中モデル 1 件（is_dynamic=False）を返し、失敗をキャッシュしないこと
    """
    with patch("openai.OpenAI") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.models.list.side_effect = error_factory()

        client = OpenAICompatClient(model_name="local-llm")
        catalog = client.list_available_models()

        assert len(catalog) == 1
        assert catalog[0].model_id == "local-llm"
        assert catalog[0].description == "OpenAI 互換モデル"
        assert catalog[0].is_dynamic is False
        assert client.get_cached_models() is None
        assert client.get_cached_model_info() is None


def test_openai_client_list_available_models_empty_and_broken_iteration_and_cache_preservation():
    """
    1. 0 件または全件 ID 不正の場合もフォールバックし、キャッシュを書き換えないこと
    2. イテレーション途中の例外でもフォールバックし、キャッシュを書き換えないこと
    3. 取得成功後に force_refresh が失敗しても既存キャッシュを保持すること
    """
    with patch("openai.OpenAI") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        client = OpenAICompatClient(model_name="current-model")

        # 空配列
        mock_sdk.models.list.return_value = []
        empty_catalog = client.list_available_models()
        assert [m.model_id for m in empty_catalog] == ["current-model"]
        assert empty_catalog[0].description == "OpenAI 互換モデル"
        assert empty_catalog[0].is_dynamic is False
        assert client.get_cached_models() is None

        # 全件 ID 不正（空文字・非文字列）
        mock_sdk.models.list.return_value = [
            SimpleNamespace(id="   ", owned_by="owner"),
            SimpleNamespace(id=None, owned_by="owner"),
            SimpleNamespace(id=123, owned_by="owner"),
        ]
        assert [m.model_id for m in client.list_available_models()] == [
            "current-model"
        ]
        assert client.get_cached_models() is None

        # イテレーション途中の例外
        def broken_iter() -> Any:
            yield SimpleNamespace(id="partial-model", owned_by="owner")
            raise RuntimeError("connection reset by peer")

        mock_sdk.models.list.return_value = broken_iter()
        assert [m.model_id for m in client.list_available_models()] == [
            "current-model"
        ]
        assert client.get_cached_models() is None

        # 取得成功後、force_refresh が失敗しても既存キャッシュは保持されること
        mock_sdk.models.list.return_value = [
            SimpleNamespace(id="model-b", owned_by="owner-b")
        ]
        good = client.list_available_models()
        assert [m.model_id for m in good] == ["model-b"]

        mock_sdk.models.list.side_effect = openai.APITimeoutError(
            request=_make_models_request()
        )
        refreshed = client.list_available_models(force_refresh=True)
        assert [m.model_id for m in refreshed] == ["current-model"]
        assert refreshed[0].is_dynamic is False
        assert [m.model_id for m in (client.get_cached_models() or [])] == ["model-b"]
        assert client.get_cached_model_info("model-b") is not None



def test_openai_client_to_openai_kwargs_converts_explicit_tool_schemas_in_mixed_tools():
    """
    _to_openai_kwargs() が通常関数と明示スキーマ付き関数の混在 tools を
    OpenAI tools 形式へ正しく変換し、返却辞書が元スキーマを汚染しないこと
    """

    def plain_tool(value: str) -> str:
        """通常ツール"""
        return value

    def mcp_tool(**kwargs):
        return kwargs

    explicit_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer"},
        },
        "required": ["query"],
        "additionalProperties": False,
    }
    attach_explicit_tool_schema(
        mcp_tool,
        name="mcp__demo__search",
        description="デモ検索ツール",
        parameters_json_schema=explicit_schema,
    )

    kwargs = OpenAICompatClient._to_openai_kwargs(
        [ChatMessage.user("hello")],
        GenerationConfig(tools=(plain_tool, mcp_tool)),
        model="gpt-4o",
    )
    tools = kwargs["tools"]
    assert len(tools) == 2

    plain_fn = tools[0]["function"]
    assert plain_fn["name"] == "plain_tool"
    assert plain_fn["parameters"]["properties"]["value"] == {"type": "string"}
    assert plain_fn["parameters"]["required"] == ["value"]

    explicit_fn = tools[1]["function"]
    assert explicit_fn["name"] == "mcp__demo__search"
    assert explicit_fn["description"] == "デモ検索ツール"
    assert explicit_fn["parameters"] == explicit_schema

    # 返却辞書を変更しても元スキーマを汚染しないこと
    explicit_fn["parameters"]["properties"]["query"]["type"] = "integer"
    explicit_fn["parameters"]["properties"]["injected"] = {"type": "string"}
    assert explicit_schema["properties"]["query"]["type"] == "string"
    assert "injected" not in explicit_schema["properties"]
