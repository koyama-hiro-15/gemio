from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gemio.core.client import GenAIClient, LLMClient, TokenUsageTracker
from gemio.core.tools import attach_explicit_tool_schema
from gemio.core.llm_types import (
    ChatMessage,
    GenerationConfig,
    MediaAttachment,
    TokenUsage,
    ToolResult,
)
from gemio.core.models import (
    AgentLogCategory,
    DEFAULT_AI_MODEL_NAME,
    DEFAULT_THINKING_LEVEL,
    EXCLUDED_MODEL_KEYWORDS,
    GEMINI_THINKING_LEVELS,
    MODEL_PRESETS,
    OPENAI_THINKING_LEVELS,
    VALID_THINKING_LEVELS,
    ModelInfo,
    extract_model_version,
    get_fallback_model_catalog,
    get_supported_thinking_levels,
    is_text_generation_model,
    is_thinking_supported,
    model_info_from_sdk,
    normalize_model_id,
    normalize_thinking_level,
    resolve_model_name,
    sort_model_catalog,
)


def _make_usage(
    prompt: int = 0,
    candidates: int = 0,
    thoughts: int = 0,
    cached: int = 0,
    tool_use: int = 0,
    total: int = 0,
) -> SimpleNamespace:
    return SimpleNamespace(
        prompt_token_count=prompt,
        candidates_token_count=candidates,
        thoughts_token_count=thoughts,
        cached_content_token_count=cached,
        tool_use_prompt_token_count=tool_use,
        total_token_count=total,
    )


def test_resolve_model_name_aliases_case_and_passthrough():
    """モデル名のエイリアス解決、Gemini 4 新モデル群、gemini-flash-latest 直接・エイリアス互換が正しく動作すること"""
    assert DEFAULT_AI_MODEL_NAME == "gemini-4-neon"
    assert resolve_model_name("default") == "gemini-4-neon"
    assert resolve_model_name("neon") == "gemini-4-neon"
    assert resolve_model_name("gemini-4") == "gemini-4-neon"
    assert resolve_model_name("4") == "gemini-4-neon"
    assert resolve_model_name("carbon") == "gemini-4-carbon"
    assert resolve_model_name("argon") == "gemini-4-argon"
    assert resolve_model_name("hydrogen") == "gemini-4-hydrogen"

    # gemini-flash-latest はプリセット・エイリアスから削除せず、直接入力時もそのまま処理されること
    assert resolve_model_name("gemini-flash-latest") == "gemini-flash-latest"
    assert resolve_model_name("flash") == "gemini-flash-latest"
    assert resolve_model_name("latest") == "gemini-flash-latest"
    assert resolve_model_name("flash-latest") == "gemini-flash-latest"

    assert resolve_model_name("flash-3.8") == "gemini-3.8-flash"
    assert resolve_model_name("3.8") == "gemini-3.8-flash"
    assert resolve_model_name("flash-3.6") == "gemini-3.6-flash"
    assert resolve_model_name("3.6") == "gemini-3.6-flash"
    assert resolve_model_name("lite") == "gemini-3.5-flash-lite"
    assert resolve_model_name("3.5-lite") == "gemini-3.5-flash-lite"
    assert resolve_model_name("3.5") == "gemini-3.5-flash-lite"
    assert resolve_model_name("3.1-lite") == "gemini-3.1-flash-lite"
    assert resolve_model_name("3.1") == "gemini-3.1-flash-lite"

    assert resolve_model_name("  CARBON  ") == "gemini-4-carbon"
    assert resolve_model_name("Flash-3.8") == "gemini-3.8-flash"
    assert resolve_model_name("  custom-fine-tuned-model  ") == "custom-fine-tuned-model"

    # provider != "gemini" の場合は Gemini エイリアスや models/ プレフィックス除去を適用しないこと
    assert resolve_model_name("  default  ", provider="openai") == "default"
    assert resolve_model_name("latest", provider="openai") == "latest"
    assert resolve_model_name("4", provider="openai") == "4"
    assert resolve_model_name("models/qwen-2.5", provider="openai") == "models/qwen-2.5"
    assert ModelInfo(model_id="gpt-4o").summary_label() == "テキスト生成モデル"

    preset_ids = [m_id for m_id, _ in MODEL_PRESETS]
    for expected_id in (
        "gemini-4-neon",
        "gemini-4-carbon",
        "gemini-4-argon",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-flash-latest",
    ):
        assert expected_id in preset_ids

    assert AgentLogCategory.TOOL == "tool"
    assert not hasattr(AgentLogCategory, "SEARCH")


def test_genai_client_initialization_model_switching_and_retry():
    """GenAIClient のAPIキー初期化、モデル動的切替、および一時的エラーの自動リトライ回復が機能すること"""
    assert GenAIClient.is_retryable_error(Exception("503 Service Unavailable")) is True
    assert GenAIClient.is_retryable_error(Exception("429 Resource Exhausted")) is True
    assert GenAIClient.is_retryable_error(TimeoutError("Request timed out")) is True
    assert GenAIClient.is_retryable_error(ConnectionError("Connection reset")) is True
    assert GenAIClient.is_retryable_error(Exception("400 Bad Request")) is False
    assert GenAIClient.is_retryable_error(Exception("403 Forbidden")) is False

    with patch("google.genai.Client") as mock_sdk_cls, patch("time.sleep"):
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk

        client = GenAIClient()
        mock_sdk_cls.assert_called_once_with()
        assert client.model_name == "gemini-4-neon"

        client.set_model("flash")
        assert client.model_name == "gemini-flash-latest"

        client.set_model("carbon")
        assert client.model_name == "gemini-4-carbon"

        ok_resp = MagicMock(
            text="回復しました",
            candidates=[],
            function_calls=None,
            usage_metadata=_make_usage(prompt=500, candidates=50, total=550),
        )
        mock_sdk.models.generate_content.side_effect = [
            Exception("503 Service Unavailable"),
            ok_resp,
        ]

        warnings: list[str] = []
        res = client.generate(
            [ChatMessage.user("hello")],
            on_retry_warning=warnings.append,
            usage_source="chat",
        )
        assert res.text == "回復しました"
        assert res.raw_response is ok_resp
        assert len(warnings) == 1
        assert "サーバー混雑または通信エラーを検知しました" in warnings[0]
        assert client.token_tracker.last_prompt_tokens == 500
        assert client.token_tracker.cumulative_total_tokens == 550

        client.close()
        mock_sdk.close.assert_called_once()

    with patch("google.genai.Client") as mock_sdk_cls:
        GenAIClient(model_name="3.8", api_key="DUMMY_GEMINI_CONTAINER_INPUT_KEY")
        mock_sdk_cls.assert_called_once_with(api_key="DUMMY_GEMINI_CONTAINER_INPUT_KEY")


def test_token_usage_tracker_separates_chat_and_compaction_sources():
    """
    TokenUsageTracker が chat / compaction のAPI呼び出し回数を区別し、
    compaction の入力トークン数で直近対話コンテキスト量（last_prompt_tokens）を上書きしないこと
    """
    tracker = TokenUsageTracker()

    # 1. 通常対話 (chat) -> last_prompt_tokens が更新される (total=0 でも内訳自動合算)
    resp_chat = SimpleNamespace(
        usage_metadata=_make_usage(prompt=2500, candidates=200, thoughts=100, cached=1000, total=0)
    )
    tracker.record(resp_chat, source="chat")
    snap1 = tracker.get_snapshot(history_messages=2)
    assert snap1["last_prompt_tokens"] == 2500
    assert snap1["last_total_tokens"] == 2800
    assert snap1["cumulative_total_tokens"] == 2800
    assert snap1["chat_api_calls"] == 1
    assert snap1["chat_history_messages"] == 2

    # 2. 要約圧縮 (compaction) -> last_prompt_tokens(2500) は維持され、累積に加算される
    resp_compact = SimpleNamespace(
        usage_metadata=_make_usage(prompt=1800, candidates=300, total=2100)
    )
    tracker.record(resp_compact, source="compaction")
    snap2 = tracker.get_snapshot()
    assert snap2["last_prompt_tokens"] == 2500
    assert snap2["compaction_api_calls"] == 1
    assert snap2["total_api_calls"] == 2
    assert snap2["cumulative_total_tokens"] == 2800 + 2100


def test_models_module_has_no_sdk_dependency_and_filters_gemini3_plus_text_models():
    """
    1. core/models.py が google.genai 等の外部SDKに依存しないこと
    2. gemini-3 以上 + generateContent 対応 + 7種の除外キーワード不含の条件で正確に絞り込めること
    3. Thinking 対応の厳密判定（MagicMock 耐性含む）およびソート条件（動的優先 -> 新バージョン優先、同一バージョン順序維持）が動作すること
    """
    import ast
    from pathlib import Path

    models_py = Path(__file__).resolve().parent.parent / "src" / "gemio" / "core" / "models.py"
    tree = ast.parse(models_py.read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])
    assert "google" not in imported_roots

    assert normalize_model_id("models/gemini-4-neon") == "gemini-4-neon"
    assert (
        normalize_model_id("publishers/google/models/gemini-3.8-flash")
        == "gemini-3.8-flash"
    )
    assert extract_model_version("models/gemini-4-neon") == (4,)
    assert extract_model_version("gemini-3.8-flash") == (3, 8)
    assert extract_model_version("gemini-flash-latest") == ()
    assert extract_model_version("gemma-3-27b-it") == ()

    # 採用対象（gemini-3以上 かつ generateContent あり かつ 除外キーワードなし）
    m_v4 = SimpleNamespace(
        name="models/gemini-4-neon",
        display_name="Gemini 4 Neon",
        description="Balanced reasoning model",
        supported_actions=["generateContent", "countTokens"],
        thinking=True,
        input_token_limit=1_048_576,
        output_token_limit=65_536,
    )
    m_v38 = SimpleNamespace(
        name="models/gemini-3.8-flash",
        supported_actions=["generateContent"],
        thinking=True,
    )
    assert is_text_generation_model(m_v4) is True
    assert is_text_generation_model(m_v38) is True

    # 除外対象: gemini-2以下 / gemini-直後が非数字 / 非Gemini / generateContentなし
    for invalid_name, actions in [
        ("models/gemini-2.5-pro", ["generateContent"]),
        ("models/gemini-2.5-flash", ["generateContent"]),
        ("models/gemini-2.0-flash", ["generateContent"]),
        ("models/gemini-2-flash", ["generateContent"]),
        ("models/gemini-1.5-pro", ["generateContent"]),
        ("models/gemini-flash-latest", ["generateContent"]),
        ("models/gemini-exp-1206", ["generateContent"]),
        ("models/gemma-3-27b-it", ["generateContent"]),
        ("models/gemini-4-embedding", ["embedContent"]),
    ]:
        assert (
            is_text_generation_model(
                SimpleNamespace(name=invalid_name, supported_actions=actions)
            )
            is False
        ), f"Expected {invalid_name} to be filtered out"

    # 除外対象: 7種の除外キーワード部分一致（中間・末尾いずれも除外）
    assert EXCLUDED_MODEL_KEYWORDS == (
        "tts",
        "image",
        "live",
        "transcribe",
        "translate",
        "omni",
        "nano-banana",
    )
    for kw in EXCLUDED_MODEL_KEYWORDS:
        m_mid = SimpleNamespace(
            name=f"models/gemini-4-{kw}-preview",
            supported_actions=["generateContent"],
        )
        m_end = SimpleNamespace(
            name=f"models/gemini-3.8-flash-{kw}",
            supported_actions=["generateContent"],
        )
        assert is_text_generation_model(m_mid) is False
        assert is_text_generation_model(m_end) is False

    assert is_text_generation_model(MagicMock()) is False

    assert is_thinking_supported(m_v4) is True
    assert is_thinking_supported(SimpleNamespace(thinking=False)) is False
    assert is_thinking_supported(SimpleNamespace(thinking=None)) is False
    assert is_thinking_supported(MagicMock()) is False

    info: ModelInfo = model_info_from_sdk(m_v4)
    assert info.model_id == "gemini-4-neon"
    assert info.is_dynamic is True
    assert info.supports_thinking is True
    assert info.format_context_limit() == "1M"

    # ソート検証: 1. 動的取得モデル優先 -> 2. バージョン降順（同一バージョン内の順序は維持）
    mixed = [
        ModelInfo(model_id="gemini-4-carbon", is_dynamic=False),
        ModelInfo(model_id="gemini-3.5-flash-lite", is_dynamic=True),
        ModelInfo(model_id="gemini-4-hydrogen", is_dynamic=True),
        ModelInfo(model_id="gemini-3.8-flash", is_dynamic=True),
        ModelInfo(model_id="gemini-4-neon", is_dynamic=True),
        ModelInfo(model_id="gemini-flash-latest", is_dynamic=False),
        ModelInfo(model_id="gemini-3.1-flash-lite", is_dynamic=False),
    ]
    sorted_ids = [m.model_id for m in sort_model_catalog(mixed)]
    assert sorted_ids == [
        # 1. is_dynamic=True 群（バージョン降順、同じ4系内は hydrogen -> neon の入力順維持）
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        # 2. is_dynamic=False 群（バージョン降順）
        "gemini-4-carbon",
        "gemini-3.1-flash-lite",
        "gemini-flash-latest",
    ]

    fallback_catalog = get_fallback_model_catalog()
    assert all(not m.is_dynamic for m in fallback_catalog)
    assert fallback_catalog[0].model_id == "gemini-4-neon"
    assert fallback_catalog[-1].model_id == "gemini-flash-latest"


def test_genai_client_dynamic_model_catalog_caching_and_thinking_fallback():
    """
    1. list_available_models() が gemini-3 以上のテキスト生成モデルのみを抽出し、バージョン降順で個別キャッシュにも登録すること
    2. supports_thinking() がキャッシュを利用して重複APIコールを行わないこと
    3. ThinkingConfig が万一 400 エラーで拒否された際に自動で設定を外して再試行すること
    """
    from google.genai import types

    with patch("google.genai.Client") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk

        mock_sdk.models.list.return_value = [
            types.Model(
                name="models/gemini-3.5-flash-lite",
                display_name="Gemini 3.5 Flash Lite",
                supported_actions=["generateContent"],
                thinking=False,
                input_token_limit=1_048_576,
            ),
            types.Model(
                name="models/gemini-4-carbon",
                display_name="Gemini 4 Carbon",
                supported_actions=["generateContent"],
                thinking=True,
                input_token_limit=2_097_152,
            ),
            types.Model(
                name="models/gemini-4-neon",
                display_name="Gemini 4 Neon",
                supported_actions=["generateContent"],
                thinking=True,
                input_token_limit=1_048_576,
            ),
            types.Model(
                name="models/gemini-3.8-flash",
                display_name="Gemini 3.8 Flash",
                supported_actions=["generateContent"],
                thinking=True,
                input_token_limit=1_048_576,
            ),
            # 以下はすべて除外されるべきモデル
            types.Model(
                name="models/gemini-2.5-pro",
                supported_actions=["generateContent"],
                thinking=True,
            ),
            types.Model(
                name="models/gemini-4-tts",
                supported_actions=["generateContent"],
                thinking=False,
            ),
            types.Model(
                name="models/gemini-4-image-gen",
                supported_actions=["generateContent"],
                thinking=False,
            ),
            types.Model(
                name="models/gemini-flash-latest",
                supported_actions=["generateContent"],
                thinking=False,
            ),
            types.Model(
                name="models/embedding-001",
                supported_actions=["embedContent"],
            ),
        ]

        client = GenAIClient(model_name="gemini-4-carbon")
        catalog = client.list_available_models()
        ids = [m.model_id for m in catalog]
        assert ids == [
            "gemini-4-carbon",
            "gemini-4-neon",
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
        ]
        assert mock_sdk.models.list.call_count == 1

        # キャッシュ済みのため再度の list() や models.get() なしで判定できること
        assert client.list_available_models() == catalog
        assert mock_sdk.models.list.call_count == 1
        assert client.supports_thinking("gemini-4-carbon") is True
        assert client.supports_thinking("gemini-3.5-flash-lite") is False
        assert mock_sdk.models.get.call_count == 0

        # 万一 ThinkingConfig 指定で 400 INVALID_ARGUMENT が返った場合、自動で外して成功すること
        ok_resp = MagicMock(
            text="フォールバック応答",
            candidates=[],
            function_calls=None,
            usage_metadata=None,
        )
        mock_sdk.models.generate_content.side_effect = [
            Exception("400 INVALID_ARGUMENT: Thinking config is not supported for this model"),
            ok_resp,
        ]
        res = client.generate(
            [ChatMessage.user("hi")],
            config=GenerationConfig(include_thoughts=True),
        )
        assert res.text == "フォールバック応答"
        assert res.raw_response is ok_resp
        assert mock_sdk.models.generate_content.call_count == 2
        second_cfg = mock_sdk.models.generate_content.call_args_list[1].kwargs["config"]
        assert "thinking_config" not in second_cfg
        # 以降は自動的に Thinking 無効として記録されること
        assert client.supports_thinking("gemini-4-carbon") is False


def test_token_usage_tracker_set_context_tokens_and_client_count_tokens():
    """
    1. TokenUsageTracker.set_context_tokens が非負整数のみを受け付け、
       累積トークンやAPI呼び出し回数を変えずに last_prompt_tokens のみを更新すること
    2. GenAIClient.count_tokens が system_instruction を先頭に含めて total_tokens を返し、
       API例外や非整数応答時は例外を送出せず None を返すこと
    """
    tracker = TokenUsageTracker()
    resp_chat = SimpleNamespace(
        usage_metadata=_make_usage(prompt=50_000, candidates=300, total=50_300)
    )
    tracker.record(resp_chat, source="chat")

    tracker.set_context_tokens(4_200)
    snap = tracker.get_snapshot()
    assert snap["last_prompt_tokens"] == 4_200
    assert snap["cumulative_total_tokens"] == 50_300
    assert snap["chat_api_calls"] == 1
    assert snap["total_api_calls"] == 1

    # bool や負数は無視されること
    tracker.set_context_tokens(True)  # type: ignore[arg-type]
    tracker.set_context_tokens(-10)
    assert tracker.last_prompt_tokens == 4_200

    with patch("google.genai.Client") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        client = GenAIClient(model_name="gemini-4-neon")

        base_messages = [ChatMessage.user("要約テキスト")]
        mock_sdk.models.count_tokens.return_value = SimpleNamespace(total_tokens=1_234)
        counted = client.count_tokens(
            base_messages,
            system_instruction="システム指示",
        )
        assert counted == 1_234
        # 呼び出し引数には system_instruction が先頭に追加され、元リストは変更されないこと
        assert len(base_messages) == 1
        called_contents = mock_sdk.models.count_tokens.call_args.kwargs["contents"]
        assert len(called_contents) == 2
        assert called_contents[0].parts[0].text == "システム指示"
        assert called_contents[1].parts[0].text == "要約テキスト"

        # 例外発生時および非整数（MagicMock 等）応答時は安全に None を返すこと
        mock_sdk.models.count_tokens.side_effect = RuntimeError("network error")
        assert client.count_tokens(base_messages) is None

        mock_sdk.models.count_tokens.side_effect = None
        mock_sdk.models.count_tokens.return_value = MagicMock()
        assert client.count_tokens(base_messages) is None


def test_genai_client_neutral_generate_roundtrip_and_thought_signature_preservation():
    """
    1. GenAIClient が LLMClient を継承し provider_name == "gemini" であること
    2. generate() で ChatMessage / GenerationConfig が google.genai.types へ適切に変換されること
       （ツール有無に応じた AutomaticFunctionCallingConfig、ThinkingConfig の制御含む）
    3. レスポンスの thoughts・tool_calls・thought_signature 付き provider_payload が無損失で次ターンへ往復すること
    4. ThinkingConfig 400 エラー自動フォールバック・503 リトライ・count_tokens(list[ChatMessage]) が動作すること
    """
    from google.genai import types

    def dummy_tool(path: str) -> str:
        return path

    with patch("google.genai.Client") as mock_sdk_cls, patch("time.sleep"):
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        client = GenAIClient(model_name="gemini-4-carbon")
        assert isinstance(client, LLMClient)
        assert client.provider_name == "gemini"

        # 1. thought パート + function_call + thought_signature 的付帯情報を含む応答の変換
        thought_part = types.Part(text="内部思考プロセス", thought=True)
        fc_part = types.Part.from_function_call(
            name="dummy_tool",
            args={"path": "src/main.py"},
        )
        # thought_signature 等を保持した元 Content オブジェクトを模倣
        raw_model_content = types.Content(role="model", parts=[thought_part, fc_part])
        sdk_fc = SimpleNamespace(name="dummy_tool", args={"path": "src/main.py"}, id="fc_1")
        cand = SimpleNamespace(content=raw_model_content)
        resp_tool = MagicMock(
            function_calls=[sdk_fc],
            candidates=[cand],
            usage_metadata=_make_usage(prompt=300, candidates=40, thoughts=80, total=420),
        )
        # tool_calls がある場合は response.text を触らないことも併せて確認
        type(resp_tool).text = property(
            lambda self: (_ for _ in ()).throw(AssertionError("should not read .text when tool_calls exist"))
        )

        resp_final = MagicMock(
            function_calls=None,
            candidates=[
                SimpleNamespace(
                    content=types.Content(
                        role="model",
                        parts=[types.Part.from_text(text="完了しました。")],
                    )
                )
            ],
            text="完了しました。",
            usage_metadata=_make_usage(prompt=450, candidates=30, total=480),
        )

        mock_sdk.models.generate_content.side_effect = [
            Exception("503 Service Unavailable"),
            resp_tool,
            resp_final,
        ]

        warnings: list[str] = []
        cfg_with_tools = GenerationConfig(
            system_instruction="システム指示",
            tools=(dummy_tool,),
            temperature=0.0,
            include_thoughts=True,
        )
        r1 = client.generate(
            [ChatMessage.user("src/main.py を確認して")],
            config=cfg_with_tools,
            on_retry_warning=warnings.append,
            usage_source="chat",
        )
        assert len(warnings) == 1
        assert r1.has_tool_calls is True
        assert r1.thoughts == ("内部思考プロセス",)
        assert r1.tool_calls[0].name == "dummy_tool"
        assert r1.tool_calls[0].arguments == {"path": "src/main.py"}
        assert r1.tool_calls[0].id == "fc_1"
        assert r1.usage == TokenUsage(
            prompt_tokens=300,
            completion_tokens=40,
            thoughts_tokens=80,
            cached_tokens=0,
            tool_use_tokens=0,
            total_tokens=420,
        )
        assert r1.assistant_message is not None
        assert r1.assistant_message.provider_name == "gemini"
        assert r1.assistant_message.provider_payload is raw_model_content
        assert client.token_tracker.last_prompt_tokens == 300

        first_call_cfg = mock_sdk.models.generate_content.call_args_list[0].kwargs["config"]
        assert first_call_cfg["tools"] == [dummy_tool]
        assert isinstance(
            first_call_cfg["automatic_function_calling"],
            types.AutomaticFunctionCallingConfig,
        )
        assert isinstance(first_call_cfg["thinking_config"], types.ThinkingConfig)

        # 2. 次ターン送信時に provider_payload が無損失で復元され、tool_result が function_response になること
        assert r1.assistant_message is not None
        r2 = client.generate(
            [
                ChatMessage.user("src/main.py を確認して"),
                r1.assistant_message,
                ChatMessage.from_tool_results(
                    [ToolResult(name="dummy_tool", result="ok", call_id="fc_1")]
                ),
            ],
            config=GenerationConfig(system_instruction="要約なし", tools=()),
        )
        assert r2.text == "完了しました。"
        second_req_kwargs = mock_sdk.models.generate_content.call_args_list[2].kwargs
        sent_contents = second_req_kwargs["contents"]
        assert sent_contents[1] is raw_model_content
        assert sent_contents[2].role == "user"
        assert sent_contents[2].parts[0].function_response.name == "dummy_tool"
        assert sent_contents[2].parts[0].function_response.response == {"result": "ok"}
        # ツール無し設定時は automatic_function_calling や thinking_config が付かないこと
        assert "automatic_function_calling" not in second_req_kwargs["config"]
        assert "thinking_config" not in second_req_kwargs["config"]

        # 3. generate() における Thinking 400 エラー時の自動フォールバック
        mock_sdk.models.generate_content.side_effect = [
            Exception("400 INVALID_ARGUMENT: Thinking config is not supported"),
            resp_final,
        ]
        r3 = client.generate(
            [ChatMessage.user("思考テスト")],
            config=GenerationConfig(include_thoughts=True),
        )
        assert r3.text == "完了しました。"
        fallback_cfg = mock_sdk.models.generate_content.call_args_list[-1].kwargs["config"]
        assert "thinking_config" not in fallback_cfg
        assert client.supports_thinking("gemini-4-carbon") is False

        # 4. count_tokens() が list[ChatMessage] を変換して処理できること
        mock_sdk.models.count_tokens.return_value = SimpleNamespace(total_tokens=777)
        counted = client.count_tokens(
            [
                ChatMessage.user("質問"),
                ChatMessage.assistant("回答"),
            ],
            system_instruction="システム",
        )
        assert counted == 777
        ct_contents = mock_sdk.models.count_tokens.call_args.kwargs["contents"]
        assert len(ct_contents) == 3
        assert ct_contents[0].parts[0].text == "システム"
        assert ct_contents[1].role == "user"
        assert ct_contents[2].role == "model"


def test_genai_client_supports_thinking_models_get_fallback_and_missing_key_error():
    """
    1. GenAIClient.supports_thinking() が未キャッシュ時に v1beta 設定付きで models.get() を呼び出し、
       v1beta 失敗時はデフォルト models.get() へフォールバックして結果をキャッシュすること
    2. GenAIClient() 初期化時に google.genai.Client() が送出する ValueError（APIキー未設定）を
       握りつぶさず呼び出し元へ透過すること
    """
    from google.genai import types

    with patch("google.genai.Client", side_effect=ValueError("Missing key inputs argument!")):
        import pytest

        with pytest.raises(ValueError, match="Missing key inputs"):
            GenAIClient()

    with patch("google.genai.Client") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk

        # 1. v1beta 呼び出しで thinking=True を取得しキャッシュすること
        mock_sdk.models.get.return_value = types.Model(
            name="models/gemini-4-neon",
            display_name="Gemini 4 Neon",
            supported_actions=["generateContent"],
            thinking=True,
            input_token_limit=1_048_576,
        )
        client = GenAIClient(model_name="gemini-4-neon")
        assert client.supports_thinking() is True
        assert mock_sdk.models.get.call_count == 1
        first_call_cfg = mock_sdk.models.get.call_args.kwargs.get("config")
        assert isinstance(first_call_cfg, types.GetModelConfig)

        # 2回目はキャッシュヒットにより models.get() を再実行しないこと
        assert client.supports_thinking("gemini-4-neon") is True
        assert mock_sdk.models.get.call_count == 1

        # 2. v1beta が失敗した場合はデフォルト models.get(model=...) へフォールバックすること
        mock_sdk.models.get.reset_mock()
        mock_sdk.models.get.side_effect = [
            RuntimeError("v1beta unsupported"),
            types.Model(
                name="models/gemini-3.8-flash",
                supported_actions=["generateContent"],
                thinking=False,
            ),
        ]
        assert client.supports_thinking("gemini-3.8-flash") is False
        assert mock_sdk.models.get.call_count == 2
        assert "config" not in mock_sdk.models.get.call_args_list[1].kwargs


def test_genai_function_declaration_from_callable_schema_compatibility():
    """
    標準型注釈（str, int, bool, str | None, list[str] | None）と get_current_tool_context() を用いる
    汎用ツール関数から google.genai.types.FunctionDeclaration.from_callable() が正常生成でき、
    内部コンテキスト引数が露出しないこと
    """
    from google.genai import types
    from gemio.core.tools import get_current_tool_context

    def sample_external_search(
        query: str,
        max_results: int = 5,
        include_domains: list[str] | None = None,
        country: str | None = None,
        include_answer: bool = False,
    ) -> str:
        """
        外部検索サンプルツールです。

        Args:
            query: 検索クエリ。
            max_results: 最大件数。
            include_domains: 対象ドメイン一覧。
            country: 優先国名。
            include_answer: 要約回答の付与可否。
        """
        ctx = get_current_tool_context()
        ctx.check_cancelled()
        return query

    fake_api_client = MagicMock(vertexai=False)
    decl = types.FunctionDeclaration.from_callable(
        client=fake_api_client,
        callable=sample_external_search,
    )
    assert decl.name == "sample_external_search"
    props = decl.parameters.properties if decl.parameters else {}
    assert set(props.keys()) == {
        "query",
        "max_results",
        "include_domains",
        "country",
        "include_answer",
    }
    assert "ctx" not in props
    assert "api_key" not in props
    assert "cancel_event" not in props


def test_genai_client_key_name_resolution_priority_and_no_fallback(monkeypatch):
    """
    1. key_name 指定時（小文字・前後空白含む）に GEMIO_API_KEY_<大文字> が
       genai.Client(api_key=...) へ渡され、client.key_name / client.api_key_env が設定されること
    2. 明示 api_key が key_name より優先されること
    3. key_name 対応の環境変数が未設定/空のとき、GEMINI_API_KEY が設定されていても
       フォールバックせず ValueError となること
    4. 解決した API キーの生値がインスタンス属性に保持されないこと
    """
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMIO_API_KEY_GEMINI_WORK", "gemio-work-secret-value")

    # 1. key_name による解決（小文字・前後空白の正規化）
    with patch("google.genai.Client") as mock_sdk_cls:
        client = GenAIClient(model_name="gemini-4-neon", key_name="  gemini_work  ")
        mock_sdk_cls.assert_called_once_with(api_key="gemio-work-secret-value")
        assert client.key_name == "GEMINI_WORK"
        assert client.api_key_env == "GEMIO_API_KEY_GEMINI_WORK"
        assert not hasattr(client, "api_key")
        assert "gemio-work-secret-value" not in repr(vars(client))

    # 2. 明示 api_key が key_name より優先されること
    with patch("google.genai.Client") as mock_sdk_cls:
        client = GenAIClient(
            model_name="gemini-4-neon",
            api_key="  explicit-gemini-key  ",
            key_name="gemini_work",
        )
        mock_sdk_cls.assert_called_once_with(api_key="explicit-gemini-key")
        assert client.key_name == "GEMINI_WORK"
        assert client.api_key_env == "GEMIO_API_KEY_GEMINI_WORK"

    # 3. 未設定時は GEMINI_API_KEY があってもフォールバックしないこと
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-key-must-not-be-used")
    monkeypatch.delenv("GEMIO_API_KEY_MISSING", raising=False)
    with patch("google.genai.Client") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            GenAIClient(model_name="gemini-4-neon", key_name="missing")
        message = str(exc_info.value)
        assert "GEMIO_API_KEY_MISSING" in message
        assert "env-gemini-key-must-not-be-used" not in message
        mock_sdk_cls.assert_not_called()

    # 空文字設定時も同様にフォールバックしないこと
    monkeypatch.setenv("GEMIO_API_KEY_EMPTYKEY", "  ")
    with patch("google.genai.Client") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            GenAIClient(model_name="gemini-4-neon", key_name="emptykey")
        assert "GEMIO_API_KEY_EMPTYKEY" in str(exc_info.value)
        mock_sdk_cls.assert_not_called()

    # 4. key_name 未指定時は従来通り genai.Client() の既定解決
    with patch("google.genai.Client") as mock_sdk_cls:
        client = GenAIClient(model_name="gemini-4-neon")
        mock_sdk_cls.assert_called_once_with()
        assert client.key_name is None
        assert client.api_key_env is None


@pytest.mark.parametrize(
    "bad_key_name",
    [
        "",
        "   ",
        "gemini-work",
        "a" * 33,
        "gemini!work",
        "sk-proj-abc123",
        "gemini work",
    ],
)
def test_genai_client_invalid_key_name_raises_without_echo(monkeypatch, bad_key_name):
    """形式不正な key_name は ValueError となり、エラーメッセージに入力生値が含まれないこと"""
    with patch("google.genai.Client") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            GenAIClient(model_name="gemini-4-neon", key_name=bad_key_name)
        message = str(exc_info.value)
        stripped = bad_key_name.strip()
        if stripped:
            assert stripped not in message
        mock_sdk_cls.assert_not_called()


def test_genai_client_key_name_with_gemio_prefix_is_rejected_with_guidance(monkeypatch):
    """GEMIO_API_KEY_ プレフィックスを重複指定した場合は専用案内エラーとなること"""
    with patch("google.genai.Client") as mock_sdk_cls:
        with pytest.raises(ValueError) as exc_info:
            GenAIClient(model_name="gemini-4-neon", key_name="GEMIO_API_KEY_GEMINI_WORK")
        message = str(exc_info.value)
        assert "GEMIO_API_KEY_" in message
        assert "除いた" in message
        assert "GEMIO_API_KEY_GEMINI_WORK" not in message
        mock_sdk_cls.assert_not_called()


def test_thinking_level_presets_and_normalization():
    """
    1. プリセット定数（共通 / Gemini / OpenAI）と get_supported_thinking_levels のプロバイダ別返却
    2. normalize_thinking_level の None -> "auto"、前後空白・大文字小文字正規化
    3. 不正文字列・数値文字列・空文字・非文字列の拒否（数値指定不可と許可値一覧の案内）
    4. Gemini プロバイダでの "none" / "max" 拒否（許可値一覧と minimal 案内）
    """
    assert DEFAULT_THINKING_LEVEL == "auto"
    assert VALID_THINKING_LEVELS == (
        "auto",
        "none",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    )
    assert GEMINI_THINKING_LEVELS == (
        "auto",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
    )
    assert OPENAI_THINKING_LEVELS == VALID_THINKING_LEVELS

    # 1. プロバイダ別の選択可能プリセット
    assert get_supported_thinking_levels() == GEMINI_THINKING_LEVELS
    assert get_supported_thinking_levels("gemini") == GEMINI_THINKING_LEVELS
    assert get_supported_thinking_levels("openai") == OPENAI_THINKING_LEVELS
    assert get_supported_thinking_levels("other-provider") == OPENAI_THINKING_LEVELS

    # 2. None -> 既定値、前後空白除去・小文字正規化
    assert normalize_thinking_level(None) == "auto"
    assert normalize_thinking_level(None, provider="openai") == "auto"
    assert normalize_thinking_level(" HIGH ") == "high"
    assert normalize_thinking_level("Minimal") == "minimal"
    assert normalize_thinking_level("  auto  ") == "auto"
    assert normalize_thinking_level("XHIGH") == "xhigh"

    # OpenAI 互換では none / max も受理されること
    assert normalize_thinking_level("none", provider="openai") == "none"
    assert normalize_thinking_level(" MAX ", provider="openai") == "max"

    # 3. プリセット外・数値文字列は拒否（数値指定不可・許可値一覧を含む）
    for bad in ("turbo", "1024", "0", "thinking_budget=1024", "high,low"):
        with pytest.raises(ValueError) as exc_info:
            normalize_thinking_level(bad)
        message = str(exc_info.value)
        assert "指定可能な値" in message
        assert "数値" in message
        assert "auto, none, minimal, low, medium, high, xhigh, max" in message

    # 空文字・空白のみは拒否
    for empty in ("", "   "):
        with pytest.raises(ValueError, match="空"):
            normalize_thinking_level(empty)

    # 文字列以外は拒否
    with pytest.raises(ValueError, match="文字列"):
        normalize_thinking_level(1024)  # type: ignore[arg-type]

    # 4. Gemini では none / max は選択不可（許可値一覧と minimal 案内を含む）
    for bad in ("none", "max"):
        with pytest.raises(ValueError) as exc_info:
            normalize_thinking_level(bad, provider="gemini")
        message = str(exc_info.value)
        assert "Gemini" in message
        assert bad in message
        assert "minimal" in message
        assert "auto, minimal, low, medium, high, xhigh" in message


def _thinking_level_value(thinking_config) -> str | None:
    """SDK の ThinkingConfig.thinking_level を比較用の小文字文字列へ正規化します。"""
    raw = getattr(thinking_config, "thinking_level", None)
    if raw is None:
        return None
    return str(getattr(raw, "value", raw)).strip().lower()


def test_genai_client_to_genai_config_thinking_level_conversion():
    """
    GenAIClient._to_genai_config() が thinking_level を ThinkingConfig へ変換し、
    auto 時は thinking_level を送らず、include_thoughts=False でも明示指定は送信し、
    none / max / プリセット外は防御的に ValueError となること
    """
    from google.genai import types

    with patch("google.genai.Client") as mock_sdk_cls:
        mock_sdk_cls.return_value = MagicMock()
        client = GenAIClient(model_name="gemini-4-carbon")

        # 1. auto + include_thoughts=True -> thinking_level は未設定
        cfg_auto = client._to_genai_config(
            GenerationConfig(include_thoughts=True),
            model="gemini-4-carbon",
        )
        assert isinstance(cfg_auto["thinking_config"], types.ThinkingConfig)
        assert cfg_auto["thinking_config"].include_thoughts is True
        assert _thinking_level_value(cfg_auto["thinking_config"]) is None

        # 2. 各プリセット指定時は thinking_level と include_thoughts が併存する
        for level in ("minimal", "low", "medium", "high", "xhigh"):
            cfg = client._to_genai_config(
                GenerationConfig(include_thoughts=True, thinking_level=level),
                model="gemini-4-carbon",
            )
            thinking_config = cfg["thinking_config"]
            assert isinstance(thinking_config, types.ThinkingConfig)
            assert _thinking_level_value(thinking_config) == level
            assert thinking_config.include_thoughts is True

        # 3. include_thoughts=False でも明示 thinking_level は送信される
        cfg_no_thoughts = client._to_genai_config(
            GenerationConfig(include_thoughts=False, thinking_level="high"),
            model="gemini-4-carbon",
        )
        thinking_config = cfg_no_thoughts["thinking_config"]
        assert _thinking_level_value(thinking_config) == "high"
        assert thinking_config.include_thoughts is None

        # 4. auto + include_thoughts=False -> thinking_config 自体が付かない
        cfg_plain = client._to_genai_config(
            GenerationConfig(),
            model="gemini-4-carbon",
        )
        assert "thinking_config" not in cfg_plain

        # 5. 前後空白・大文字は正規化される
        cfg_norm = client._to_genai_config(
            GenerationConfig(thinking_level="  HIGH  "),
            model="gemini-4-carbon",
        )
        assert _thinking_level_value(cfg_norm["thinking_config"]) == "high"

        # 6. Gemini 非対応の none / max は防御的に ValueError
        for bad in ("none", "max"):
            with pytest.raises(ValueError, match="Gemini"):
                client._to_genai_config(
                    GenerationConfig(thinking_level=bad),
                    model="gemini-4-carbon",
                )

        # 7. プリセット外・数値文字列も防御的に ValueError
        for bad in ("turbo", "1024"):
            with pytest.raises(ValueError, match="指定可能な値"):
                client._to_genai_config(
                    GenerationConfig(thinking_level=bad),
                    model="gemini-4-carbon",
                )

        # 8. config=None は None を返す
        assert client._to_genai_config(None, model="gemini-4-carbon") is None


def test_genai_client_generate_explicit_thinking_level_skips_400_fallback():
    """
    generate() の Thinking 400 フォールバックが auto 時のみ働き、
    明示指定時は is_thinking_unsupported_error に該当する 400 でも
    フォールバックせず即座に送出し、_thinking_disabled_models を汚染しないこと
    """
    with patch("google.genai.Client") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk

        ok_resp = MagicMock(
            text="成功",
            candidates=[],
            function_calls=None,
            usage_metadata=None,
        )

        # 1. auto（既定）時は従来通り 400 Thinking エラーで自動フォールバックする
        client_auto = GenAIClient(model_name="gemini-4-carbon")
        mock_sdk.models.generate_content.side_effect = [
            Exception("400 INVALID_ARGUMENT: Thinking config is not supported"),
            ok_resp,
        ]
        res_auto = client_auto.generate(
            [ChatMessage.user("hi")],
            config=GenerationConfig(include_thoughts=True),
        )
        assert res_auto.text == "成功"
        assert mock_sdk.models.generate_content.call_count == 2
        assert "gemini-4-carbon" in client_auto._thinking_disabled_models

        # 2. 明示指定時はフォールバックせず即座に送出し、記録も汚染しない
        client_explicit = GenAIClient(model_name="gemini-4-neon")
        mock_sdk.models.generate_content.reset_mock()
        mock_sdk.models.generate_content.side_effect = Exception(
            "400 INVALID_ARGUMENT: thinking_level is not supported for this model"
        )
        with pytest.raises(Exception, match="thinking_level is not supported"):
            client_explicit.generate(
                [ChatMessage.user("hi")],
                config=GenerationConfig(
                    include_thoughts=True,
                    thinking_level="xhigh",
                ),
            )
        assert mock_sdk.models.generate_content.call_count == 1
        assert client_explicit._thinking_disabled_models == set()
        sent_cfg = mock_sdk.models.generate_content.call_args.kwargs["config"]
        assert _thinking_level_value(sent_cfg["thinking_config"]) == "xhigh"


def test_genai_client_to_genai_config_maps_all_seven_sampling_params():
    """
    _to_genai_config() が 7 パラメータを同名キーで送信し、
    未指定（None）時はキー自体を送信しないこと
    """
    with patch("google.genai.Client") as mock_sdk_cls:
        mock_sdk_cls.return_value = MagicMock()
        client = GenAIClient(model_name="gemini-4-carbon")

        cfg = client._to_genai_config(
            GenerationConfig(
                temperature=0.6,
                top_p=0.95,
                top_k=20,
                max_output_tokens=8192,
                presence_penalty=0.4,
                frequency_penalty=-0.5,
                seed=42,
            ),
            model="gemini-4-carbon",
        )
        assert cfg["temperature"] == 0.6
        assert cfg["top_p"] == 0.95
        assert cfg["top_k"] == 20
        assert cfg["max_output_tokens"] == 8192
        assert cfg["presence_penalty"] == 0.4
        assert cfg["frequency_penalty"] == -0.5
        assert cfg["seed"] == 42

        cfg_none = client._to_genai_config(
            GenerationConfig(),
            model="gemini-4-carbon",
        )
        for key in (
            "temperature",
            "top_p",
            "top_k",
            "max_output_tokens",
            "presence_penalty",
            "frequency_penalty",
            "seed",
        ):
            assert key not in cfg_none


def test_genai_client_to_genai_contents_converts_user_attachments_and_empty_text():
    """
    GenAIClient._to_genai_contents() が user メッセージの添付を types.Part.from_bytes へ
    変換し、本文空＋添付のみにも対応すること（本文・添付とも空なら空テキスト Part を 1 件）
    """
    png_attachment = MediaAttachment(
        mime_type="image/png",
        data=b"PNGDATA",
        display_name="screen.png",
    )
    pdf_attachment = MediaAttachment(
        mime_type="application/pdf",
        data=b"PDFDATA",
        display_name="spec.pdf",
    )

    messages = [
        ChatMessage.user("画像を確認して", attachments=[png_attachment]),
        ChatMessage.user("", attachments=[pdf_attachment]),
        ChatMessage.user(""),
    ]
    contents = GenAIClient._to_genai_contents(messages)

    assert len(contents) == 3
    assert contents[0].role == "user"
    assert len(contents[0].parts) == 2
    assert contents[0].parts[0].text == "画像を確認して"
    assert contents[0].parts[1].inline_data.mime_type == "image/png"
    assert contents[0].parts[1].inline_data.data == b"PNGDATA"

    # 本文空＋添付のみでも有効な user Content として添付 Part のみ送信する
    assert contents[1].role == "user"
    assert len(contents[1].parts) == 1
    assert contents[1].parts[0].inline_data.mime_type == "application/pdf"
    assert contents[1].parts[0].inline_data.data == b"PDFDATA"

    # 本文・添付とも空の場合は従来通り空テキスト Part を 1 件入れる
    assert contents[2].role == "user"
    assert len(contents[2].parts) == 1
    assert contents[2].parts[0].text == ""


def test_genai_client_sampling_param_400_error_does_not_fallback():
    """
    サンプリングパラメータ起因の 400 エラー時は自動フォールバック（除去リトライ）せず、
    SDK 呼び出し 1 回で即座にエラー送出されること
    """
    with patch("google.genai.Client") as mock_sdk_cls, patch("time.sleep") as mock_sleep:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.models.generate_content.side_effect = Exception(
            "400 INVALID_ARGUMENT: temperature is not supported for this model"
        )
        client = GenAIClient(model_name="gemini-4-carbon")
        warnings: list[str] = []

        with pytest.raises(Exception, match="temperature is not supported"):
            client.generate(
                [ChatMessage.user("hi")],
                config=GenerationConfig(temperature=0.6, include_thoughts=True),
                on_retry_warning=warnings.append,
            )

        assert mock_sdk.models.generate_content.call_count == 1
        assert warnings == []
        mock_sleep.assert_not_called()
        sent_cfg = mock_sdk.models.generate_content.call_args.kwargs["config"]
        assert sent_cfg["temperature"] == 0.6
        assert "thinking_config" in sent_cfg


def test_genai_client_to_genai_config_converts_explicit_tool_schemas():
    """
    GenAIClient._to_genai_config() が通常関数のみ・明示スキーマ付き関数のみ・混在の
    それぞれで tools を後方互換を保って変換すること
    """
    from google.genai import types

    with patch("google.genai.Client") as mock_sdk_cls:
        mock_sdk_cls.return_value = MagicMock()
        client = GenAIClient(model_name="gemini-4-carbon")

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

        # 1. 通常関数のみ: 従来通り関数リストそのまま
        cfg_plain = client._to_genai_config(
            GenerationConfig(tools=(plain_tool,)),
            model="gemini-4-carbon",
        )
        assert cfg_plain["tools"] == [plain_tool]

        # 2. 明示スキーマ付き関数のみ: types.Tool(function_declarations=[...]) へ変換
        cfg_explicit = client._to_genai_config(
            GenerationConfig(tools=(mcp_tool,)),
            model="gemini-4-carbon",
        )
        explicit_tools = cfg_explicit["tools"]
        assert len(explicit_tools) == 1
        assert isinstance(explicit_tools[0], types.Tool)
        declarations = explicit_tools[0].function_declarations
        assert len(declarations) == 1
        decl = declarations[0]
        assert isinstance(decl, types.FunctionDeclaration)
        assert decl.name == "mcp__demo__search"
        assert decl.description == "デモ検索ツール"
        assert decl.parameters_json_schema == explicit_schema

        # 3. 混在: 通常関数はそのまま残し、明示スキーマ群は types.Tool として含まれる
        cfg_mixed = client._to_genai_config(
            GenerationConfig(tools=(plain_tool, mcp_tool)),
            model="gemini-4-carbon",
        )
        mixed_tools = cfg_mixed["tools"]
        assert len(mixed_tools) == 2
        assert mixed_tools[0] is plain_tool
        assert isinstance(mixed_tools[1], types.Tool)
        mixed_decls = mixed_tools[1].function_declarations
        assert [d.name for d in mixed_decls] == ["mcp__demo__search"]
        assert mixed_decls[0].parameters_json_schema == explicit_schema

        # 4. description 空時は "<name> tool" フォールバック
        def unnamed_desc_tool(**kwargs):
            return kwargs

        attach_explicit_tool_schema(
            unnamed_desc_tool,
            name="mcp__demo__empty",
            description="",
            parameters_json_schema={},
        )
        cfg_empty_desc = client._to_genai_config(
            GenerationConfig(tools=(unnamed_desc_tool,)),
            model="gemini-4-carbon",
        )
        decl_empty = cfg_empty_desc["tools"][0].function_declarations[0]
        assert decl_empty.description == "mcp__demo__empty tool"
        assert decl_empty.parameters_json_schema == {
            "type": "object",
            "properties": {},
        }
