import ast
from pathlib import Path
import pytest

from gemio.core.llm_client import LLMClient, TokenUsageTracker
from gemio.core.llm_types import (
    ChatMessage,
    GenerationConfig,
    LLMResponse,
    MediaAttachment,
    SamplingConfig,
    TokenUsage,
    ToolCall,
    ToolResult,
)
from gemio.core.models import ModelInfo
from tests.helpers.fake_client import FakeLLMClient


def _collect_imported_roots(file_path: Path) -> set[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_neutral_llm_modules_have_no_external_sdk_dependency():
    """
    core/llm_types.py, core/llm_client.py, および tests/helpers/fake_client.py が
    google-genai 等の外部SDKやUIライブラリに一切依存しないこと
    """
    project_root = Path(__file__).resolve().parent.parent
    forbidden_roots = {"google", "openai", "anthropic", "textual", "rich"}

    for rel_path in (
        "src/gemio/core/llm_types.py",
        "src/gemio/core/llm_client.py",
        "tests/helpers/fake_client.py",
    ):
        imported = _collect_imported_roots(project_root / rel_path)
        assert not (imported & forbidden_roots), (
            f"{rel_path} must not import external SDK/UI packages: {imported & forbidden_roots}"
        )


def test_chat_message_factories_and_with_text_resets_provider_payload():
    """
    ChatMessage の各種ファクトリメソッドが正しく動作し、
    with_text() でテキスト差し替え時に provider_name / provider_payload がリセットされること
    """
    user_msg = ChatMessage.user("こんにちは")
    assert user_msg.role == "user"
    assert user_msg.text == "こんにちは"
    assert user_msg.tool_calls == ()

    tc = ToolCall(name="read_file", arguments={"file_path": "README.md"}, id="call_1")
    assert tc.arguments == {"file_path": "README.md"}

    opaque = object()
    asst_msg = ChatMessage.assistant(
        text="確認します。",
        tool_calls=[tc],
        thoughts=["思考メモ"],
        provider_name="gemini",
        provider_payload=opaque,
    )
    assert asst_msg.role == "assistant"
    assert asst_msg.tool_calls == (tc,)
    assert asst_msg.thoughts == ("思考メモ",)
    assert asst_msg.provider_name == "gemini"
    assert asst_msg.provider_payload is opaque

    # with_text() はプロバイダ固有ペイロードを引き継がずクリアする
    edited_msg = asst_msg.with_text("書き換えたテキスト")
    assert edited_msg.text == "書き換えたテキスト"
    assert edited_msg.provider_name is None
    assert edited_msg.provider_payload is None
    assert edited_msg.tool_calls == (tc,)

    tool_single = ChatMessage.tool_result("read_file", "file body", call_id="call_1")
    assert tool_single.role == "tool"
    assert tool_single.tool_results == (
        ToolResult(name="read_file", result="file body", call_id="call_1"),
    )

    tool_multi = ChatMessage.from_tool_results(
        [
            ToolResult(name="t1", result="r1", call_id="c1"),
            ToolResult(name="t2", result="r2", call_id="c2"),
        ]
    )
    assert len(tool_multi.tool_results) == 2


def test_chat_message_attachments_factories_totals_and_with_text_preservation():
    """
    ChatMessage の attachments 既定値・user() 拡張・total_attachment_bytes、
    および with_text() が既存添付を保持しつつプロバイダ固有ペイロードをクリアすること
    """
    att_image = MediaAttachment(
        mime_type="image/png",
        data=b"a" * 10,
        display_name="screen.png",
        width=64,
        height=32,
    )
    att_pdf = MediaAttachment(
        mime_type="application/pdf",
        data=b"b" * 20,
        display_name="spec.pdf",
    )

    default_msg = ChatMessage.user("こんにちは")
    assert default_msg.attachments == ()
    assert default_msg.total_attachment_bytes == 0

    attachment_msg = ChatMessage.user("", attachments=[att_image, att_pdf])
    assert attachment_msg.role == "user"
    assert attachment_msg.text == ""
    assert attachment_msg.attachments == (att_image, att_pdf)
    assert attachment_msg.total_attachment_bytes == 30

    provider_msg = ChatMessage(
        role="user",
        text="元のテキスト",
        attachments=[att_image],
        provider_name="gemini",
        provider_payload=object(),
    )
    edited = provider_msg.with_text("差し替えテキスト")
    assert edited.text == "差し替えテキスト"
    assert edited.attachments == (att_image,)
    assert edited.provider_name is None
    assert edited.provider_payload is None


def test_generation_config_and_llm_response_normalization():
    """
    GenerationConfig の tools タプル正規化と、
    LLMResponse の assistant_message 自動補完・has_tool_calls プロパティが動作すること
    """
    def sample_tool() -> str:
        return "ok"

    cfg = GenerationConfig(
        system_instruction="sys",
        tools=[sample_tool],  # type: ignore[arg-type]
        include_thoughts=True,
    )
    assert cfg.tools == (sample_tool,)
    assert cfg.disable_automatic_function_calling is True

    resp_text = LLMResponse(text="回答です")
    assert resp_text.has_tool_calls is False
    assert resp_text.assistant_message is not None
    assert resp_text.assistant_message.role == "assistant"
    assert resp_text.assistant_message.text == "回答です"

    tc = ToolCall(name="sample_tool", arguments={"a": 1})
    resp_tool = LLMResponse(tool_calls=[tc], thoughts=["思考1"])  # type: ignore[arg-type]
    assert resp_tool.has_tool_calls is True
    assert resp_tool.tool_calls == (tc,)
    assert resp_tool.thoughts == ("思考1",)
    assert resp_tool.assistant_message is not None
    assert resp_tool.assistant_message.tool_calls == (tc,)


def test_token_usage_tracker_supports_neutral_token_usage_and_llm_response():
    """
    TokenUsageTracker.record() が TokenUsage と LLMResponse を受理し、
    chat / compaction の分離集計と total_tokens==0 時の合算補完を行うこと
    """
    tracker = TokenUsageTracker()

    tracker.record(
        TokenUsage(
            prompt_tokens=1_000,
            completion_tokens=200,
            thoughts_tokens=50,
            cached_tokens=400,
            tool_use_tokens=30,
            total_tokens=0,
        ),
        source="chat",
    )
    snap1 = tracker.get_snapshot()
    assert snap1["last_prompt_tokens"] == 1_000
    assert snap1["last_candidates_tokens"] == 200
    assert snap1["last_total_tokens"] == 1_280
    assert snap1["cumulative_total_tokens"] == 1_280
    assert snap1["cumulative_cached_tokens"] == 400
    assert snap1["chat_api_calls"] == 1

    resp = LLMResponse(
        text="要約",
        usage=TokenUsage(prompt_tokens=600, completion_tokens=100, total_tokens=700),
    )
    tracker.record(resp, source="compaction")
    snap2 = tracker.get_snapshot()
    assert snap2["last_prompt_tokens"] == 1_000  # compaction では上書きしない
    assert snap2["compaction_api_calls"] == 1
    assert snap2["total_api_calls"] == 2
    assert snap2["cumulative_total_tokens"] == 1_280 + 700

    # usage=None の LLMResponse でも呼び出し回数のみ加算してエラーにならないこと
    tracker.record(LLMResponse(text="no usage"), source="chat")
    assert tracker.get_snapshot()["chat_api_calls"] == 2


def test_fake_llm_client_scripting_recording_and_factory():
    """
    FakeLLMClient が LLMClient 契約を満たし、応答キュー・例外送出・コールバック・
    スナップショット記録・モデルカタログキャッシュ・Thinking判定・factory生成を行えること
    """
    models = [
        ModelInfo(model_id="gemini-4-carbon", supports_thinking=True, is_dynamic=True),
        ModelInfo(model_id="gemini-3.5-flash-lite", supports_thinking=False, is_dynamic=True),
    ]
    client = FakeLLMClient(
        model_name="carbon",
        responses=[
            LLMResponse(
                text="1回目",
                usage=TokenUsage(prompt_tokens=100, completion_tokens=20, total_tokens=120),
            ),
            RuntimeError("temporary failure"),
            lambda msgs, cfg, mdl: LLMResponse(text=f"echo:{msgs[-1].text}:{mdl}"),
        ],
        available_models=models,
        count_tokens_result=321,
    )
    assert isinstance(client, LLMClient)
    assert client.provider_name == "fake"
    assert client.model_name == "gemini-4-carbon"

    # 1. 初回モデル未キャッシュ -> list_available_models() でキャッシュ反映 & Thinking 判定連携
    assert client.get_cached_models() is None
    listed = client.list_available_models()
    assert [m.model_id for m in listed] == ["gemini-4-carbon", "gemini-3.5-flash-lite"]
    assert client.list_models_calls == 1
    assert client.list_available_models() == listed
    assert client.list_models_calls == 1
    assert client.supports_thinking("gemini-4-carbon") is True
    assert client.supports_thinking("gemini-3.5-flash-lite") is False

    # 2. 1回目の生成と呼び出し履歴のスナップショット不変性
    mutable_msgs = [ChatMessage.user("hello")]
    r1 = client.generate(mutable_msgs, GenerationConfig(temperature=0.2))
    mutable_msgs.append(ChatMessage.user("mutated later"))
    assert r1.text == "1回目"
    assert len(client.generate_calls[0].messages) == 1
    assert client.token_tracker.last_prompt_tokens == 100

    # 3. 例外スクリプト
    with pytest.raises(RuntimeError, match="temporary failure"):
        client.generate([ChatMessage.user("fail")])

    # 4. コールバックスクリプトと queue_response
    r3 = client.generate([ChatMessage.user("ping")], model="neon")
    assert r3.text == "echo:ping:gemini-4-neon"

    client.queue_response(LLMResponse(text="queued"))
    assert client.generate([ChatMessage.user("q")]).text == "queued"

    # 5. count_tokens と close
    assert client.count_tokens([ChatMessage.user("abc")], system_instruction="sys") == 321
    assert len(client.count_tokens_calls) == 1
    assert client.closed is False
    client.close()
    assert client.closed is True

    # 6. make_factory
    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        responses=[LLMResponse(text="from_factory")],
    )
    built = factory(model_name="3.8", api_key="DUMMY_KEY")
    assert len(created) == 1
    assert built.model_name == "gemini-3.8-flash"
    assert built.init_api_key == "DUMMY_KEY"
    assert built.generate([ChatMessage.user("hi")]).text == "from_factory"


def test_generation_config_thinking_level_default_explicit_and_frozen():
    """
    GenerationConfig.thinking_level が既定値 "auto" を持ち、明示指定でき、
    既存フィールドの既定値を壊さず frozen（不変）であること
    """
    from dataclasses import FrozenInstanceError

    from gemio.core.models import DEFAULT_THINKING_LEVEL

    assert DEFAULT_THINKING_LEVEL == "auto"

    default_cfg = GenerationConfig()
    assert default_cfg.thinking_level == "auto"
    # 既存フィールドの既定値が維持されていること
    assert default_cfg.system_instruction == ""
    assert default_cfg.tools == ()
    assert default_cfg.temperature is None
    assert default_cfg.response_mime_type == "text/plain"
    assert default_cfg.include_thoughts is False
    assert default_cfg.disable_automatic_function_calling is True
    assert default_cfg.max_output_tokens is None
    # サンプリング 7 パラメータは既定値 None（未指定＝API へキー自体を送信しない）
    assert default_cfg.top_p is None
    assert default_cfg.top_k is None
    assert default_cfg.presence_penalty is None
    assert default_cfg.frequency_penalty is None
    assert default_cfg.seed is None

    explicit_cfg = GenerationConfig(include_thoughts=True, thinking_level="high")
    assert explicit_cfg.thinking_level == "high"
    assert explicit_cfg.include_thoughts is True

    # frozen=True のため属性再代入は FrozenInstanceError となること
    with pytest.raises(FrozenInstanceError):
        explicit_cfg.thinking_level = "low"  # type: ignore[misc]


def test_sampling_config_valid_full_boundary_and_int_float_normalization():
    """SamplingConfig 正常系: 全 7 項目指定・境界値・int 指定時の float 正規化を検証する"""
    full = SamplingConfig(
        temperature=0.6,
        top_p=0.95,
        top_k=20,
        max_output_tokens=8192,
        presence_penalty=0.4,
        frequency_penalty=-0.5,
        seed=42,
    )
    assert full.temperature == 0.6
    assert full.top_p == 0.95
    assert full.top_k == 20
    assert full.max_output_tokens == 8192
    assert full.presence_penalty == 0.4
    assert full.frequency_penalty == -0.5
    assert full.seed == 42
    assert full.is_empty is False

    # 境界値（下限・上限・最小値・seed の 0 と負値）
    low = SamplingConfig(
        temperature=0.0,
        top_p=0.0,
        top_k=1,
        max_output_tokens=1,
        presence_penalty=-2.0,
        frequency_penalty=-2.0,
        seed=0,
    )
    assert low.temperature == 0.0
    assert low.top_p == 0.0
    assert low.top_k == 1
    assert low.max_output_tokens == 1
    assert low.presence_penalty == -2.0
    assert low.frequency_penalty == -2.0
    assert low.seed == 0

    high = SamplingConfig(
        temperature=2.0,
        top_p=1.0,
        presence_penalty=2.0,
        frequency_penalty=2.0,
        seed=-42,
    )
    assert high.temperature == 2.0
    assert high.top_p == 1.0
    assert high.presence_penalty == 2.0
    assert high.frequency_penalty == 2.0
    assert high.seed == -42

    # int 指定時は float へ正規化される
    normalized = SamplingConfig(
        temperature=1,
        top_p=1,
        presence_penalty=0,
        frequency_penalty=-1,
    )
    assert isinstance(normalized.temperature, float)
    assert normalized.temperature == 1.0
    assert isinstance(normalized.top_p, float)
    assert normalized.top_p == 1.0
    assert isinstance(normalized.presence_penalty, float)
    assert normalized.presence_penalty == 0.0
    assert isinstance(normalized.frequency_penalty, float)
    assert normalized.frequency_penalty == -1.0


@pytest.mark.parametrize(
    "field",
    [
        "temperature",
        "top_p",
        "top_k",
        "max_output_tokens",
        "presence_penalty",
        "frequency_penalty",
        "seed",
    ],
)
@pytest.mark.parametrize("bool_value", [True, False])
def test_sampling_config_rejects_bool_for_all_fields(field, bool_value):
    """bool は Python では int のサブクラスだが、全 7 項目で明示的に拒否されること"""
    with pytest.raises(ValueError, match="bool"):
        SamplingConfig(**{field: bool_value})


@pytest.mark.parametrize(
    "field",
    ["temperature", "top_p", "presence_penalty", "frequency_penalty"],
)
@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
def test_sampling_config_rejects_non_finite_float_params(field, bad_value):
    """実数系 4 項目で NaN / inf / -inf が拒否されること"""
    with pytest.raises(ValueError, match="NaN"):
        SamplingConfig(**{field: bad_value})


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("temperature", -0.1),
        ("temperature", 2.1),
        ("top_p", -0.1),
        ("top_p", 1.1),
        ("presence_penalty", -2.1),
        ("presence_penalty", 2.1),
        ("frequency_penalty", -2.1),
        ("frequency_penalty", 2.1),
    ],
)
def test_sampling_config_rejects_out_of_range_float_params(field, bad_value):
    """実数系 4 項目で範囲外の値が拒否されること"""
    with pytest.raises(ValueError):
        SamplingConfig(**{field: bad_value})


@pytest.mark.parametrize(
    "field",
    ["temperature", "top_p", "presence_penalty", "frequency_penalty"],
)
@pytest.mark.parametrize("bad_value", ["0.5", "high", ""])
def test_sampling_config_rejects_string_for_float_params(field, bad_value):
    """実数系 4 項目で文字列が拒否されること"""
    with pytest.raises(ValueError):
        SamplingConfig(**{field: bad_value})


@pytest.mark.parametrize("field", ["top_k", "max_output_tokens", "seed"])
@pytest.mark.parametrize("bad_value", [20.0, 1.5, "20"])
def test_sampling_config_rejects_float_and_string_for_int_params(field, bad_value):
    """整数系 3 項目で float（20.0 等）や文字列が拒否されること"""
    with pytest.raises(ValueError):
        SamplingConfig(**{field: bad_value})


@pytest.mark.parametrize("field", ["top_k", "max_output_tokens"])
@pytest.mark.parametrize("bad_value", [0, -1])
def test_sampling_config_rejects_non_positive_top_k_and_max_output_tokens(field, bad_value):
    """top_k / max_output_tokens は 1 未満が拒否されること"""
    with pytest.raises(ValueError):
        SamplingConfig(**{field: bad_value})


def test_sampling_config_is_empty_and_merge_with_semantics():
    """is_empty プロパティおよび merge_with() の部分上書き・None 指定・元の不変性を検証する"""
    empty = SamplingConfig()
    assert empty.is_empty is True
    # 0 / 0.0 は「指定あり」であり未指定（None）ではない
    assert SamplingConfig(temperature=0.0).is_empty is False
    assert SamplingConfig(seed=0).is_empty is False

    base = SamplingConfig(
        temperature=0.6,
        top_p=0.95,
        top_k=20,
        max_output_tokens=8192,
        presence_penalty=0.1,
        frequency_penalty=0.2,
        seed=1,
    )
    override = SamplingConfig(temperature=1.0, presence_penalty=0.4)

    merged = base.merge_with(override)
    assert merged.temperature == 1.0
    assert merged.top_p == 0.95
    assert merged.top_k == 20
    assert merged.max_output_tokens == 8192
    assert merged.presence_penalty == 0.4
    assert merged.frequency_penalty == 0.2
    assert merged.seed == 1

    # 元のインスタンスは不変
    assert base.temperature == 0.6
    assert base.presence_penalty == 0.1

    # override=None は base のコピー相当（別インスタンス）
    same = base.merge_with(None)
    assert same == base
    assert same is not base

    # override 側の None は base の値を消さない
    partial = base.merge_with(SamplingConfig(top_k=None))
    assert partial.top_k == 20


def test_generation_config_sampling_defaults_and_strict_validation():
    """GenerationConfig の 7 項目既定 None および __post_init__ による不正値拒否を検証する"""
    cfg = GenerationConfig()
    for field in (
        "temperature",
        "top_p",
        "top_k",
        "max_output_tokens",
        "presence_penalty",
        "frequency_penalty",
        "seed",
    ):
        assert getattr(cfg, field) is None

    with pytest.raises(ValueError):
        GenerationConfig(temperature=3.0)
    with pytest.raises(ValueError):
        GenerationConfig(temperature=True)
    with pytest.raises(ValueError):
        GenerationConfig(top_p=float("nan"))
    with pytest.raises(ValueError):
        GenerationConfig(top_k=0)
    with pytest.raises(ValueError):
        GenerationConfig(max_output_tokens=20.0)
    with pytest.raises(ValueError):
        GenerationConfig(presence_penalty=2.5)
    with pytest.raises(ValueError):
        GenerationConfig(frequency_penalty=-2.5)
    with pytest.raises(ValueError):
        GenerationConfig(seed=1.5)
