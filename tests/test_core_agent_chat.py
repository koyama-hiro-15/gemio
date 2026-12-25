import threading

import pytest

from gemio.core.agent import ChatAgent
from gemio.core.context import ChatSession
from gemio.core.exceptions import AttachmentSizeLimitError
from gemio.core.llm_types import (
    LLMResponse,
    MediaAttachment,
    SamplingConfig,
    TokenUsage,
    ToolCall,
)
from gemio.core.models import AgentLogCategory
from gemio.core.prompts import SystemPromptComposer
from gemio.core.tools import StaticToolProvider, ToolRegistry
from gemio.core.tools import agent_tools as core_tools
from gemio.project.base import Project
from tests.helpers.fake_client import FakeLLMClient


def test_chat_agent_separation_and_prompt_snapshot_and_log_categories():
    """
    ChatAgent から検索機能が分離され、MaterialStore 操作ツールもAIへ公開されていないこと、
    および明示的な AgentLogCategory 通知と ChatTurnResult の返却が正しく動作すること
    """
    def dummy_tool():
        return 42

    started = False
    ended = False

    def on_start():
        nonlocal started
        started = True

    def on_end():
        nonlocal ended
        ended = True

    client = FakeLLMClient(
        model_name="gemini-flash-latest",
        responses=[LLMResponse(text="通常の応答です。")],
    )
    session = ChatSession()
    agent = ChatAgent(
        client=client,
        tools=[dummy_tool] + core_tools,
        session=session,
        on_prompt_start=on_start,
        on_prompt_end=on_end,
    )

    # 検索関連メソッドが存在せず、ツール群にも MaterialStore 操作ツールが含まれないこと
    assert not hasattr(agent, "process_search_prompt")
    assert not hasattr(agent, "search_history")
    tool_names = {t.__name__ for t in agent.tools}
    assert not any("material" in name.lower() for name in tool_names)

    categorized_logs: list[tuple[str, str | None]] = []

    def ui_like_logger(msg: str, category: str | None = None) -> None:
        categorized_logs.append((msg, category))

    result = agent.process_prompt("計算して", on_log_append=ui_like_logger)

    assert started is True and ended is True
    assert result.response_text == "通常の応答です。"
    assert result.aborted is False
    assert result.turn.user_prompt == "計算して"
    assert result.turn.assistant_response == "通常の応答です。"

    assert [cat for _, cat in categorized_logs] == [
        AgentLogCategory.USER,
        AgentLogCategory.ASSISTANT,
    ]

    assert len(client.generate_calls) == 1
    sent_cfg = client.generate_calls[0].config
    assert sent_cfg is not None
    assert list(sent_cfg.tools) == [dummy_tool] + core_tools
    assert session.history.turn_count == 1
    assert session.history.message_count == 2


def test_agent_process_prompt_accepts_attachment_only_and_records_history():
    """
    本文空＋添付のみの送信が許可され、送信メッセージ・履歴ターン・履歴合計バイト数へ
    添付が正しく保持されること
    """
    attachment = MediaAttachment(
        mime_type="image/png",
        data=b"img" * 10,
        display_name="screen.png",
        width=100,
        height=50,
    )
    client = FakeLLMClient(responses=[LLMResponse(text="画像を確認しました。")])
    agent = ChatAgent(client=client, tools=[])

    res = agent.process_prompt("", attachments=[attachment], on_log_append=lambda _: None)

    assert res.aborted is False
    assert res.response_text == "画像を確認しました。"
    assert res.turn.user_prompt == ""
    assert res.turn.attachments == (attachment,)
    assert res.turn.contents[0].role == "user"
    assert res.turn.contents[0].text == ""
    assert res.turn.contents[0].attachments == (attachment,)
    assert res.turn.total_attachment_bytes == attachment.size_bytes
    assert agent.session.history.total_attachment_bytes == attachment.size_bytes

    sent_message = client.generate_calls[0].messages[0]
    assert sent_message.role == "user"
    assert sent_message.text == ""
    assert sent_message.attachments == (attachment,)


def test_agent_process_prompt_attachment_size_guard_blocks_before_api_call():
    """
    履歴内添付 + 今回添付の合計が 15MB を超える場合、API 呼び出しを行わず
    AttachmentSizeLimitError を送出し、履歴を変更しないこと
    """
    old_attachment = MediaAttachment(
        mime_type="image/png",
        data=b"a" * (8 * 1024 * 1024),
        display_name="old.png",
    )
    new_attachment = MediaAttachment(
        mime_type="image/png",
        data=b"b" * (8 * 1024 * 1024),
        display_name="new.png",
    )

    client = FakeLLMClient(
        responses=[
            LLMResponse(text="1ターン目完了"),
            LLMResponse(text="呼ばれないはず"),
        ]
    )
    agent = ChatAgent(client=client, tools=[])
    agent.process_prompt(
        "1ターン目",
        attachments=[old_attachment],
        on_log_append=lambda _: None,
    )
    assert len(client.generate_calls) == 1
    history_bytes_before = agent.session.history.total_attachment_bytes
    turn_count_before = agent.session.history.turn_count

    with pytest.raises(AttachmentSizeLimitError) as exc_info:
        agent.process_prompt(
            "2ターン目",
            attachments=[new_attachment],
            on_log_append=lambda _: None,
        )

    message = str(exc_info.value)
    assert "/compact" in message
    assert "添付を解除" in message
    assert "15MB" in message

    # API は追加呼び出しされず、履歴も汚染されないこと
    assert len(client.generate_calls) == 1
    assert agent.session.history.turn_count == turn_count_before
    assert agent.session.history.total_attachment_bytes == history_bytes_before


def test_agent_process_prompt_warns_animated_gif_and_continues():
    """
    アニメーション GIF が含まれる場合、AgentLogCategory.WARNING で警告ログを出力しつつ
    送信を継続し、静的画像には警告を出さないこと
    """
    animated_gif = MediaAttachment(
        mime_type="image/gif",
        data=b"gifdata",
        display_name="sample.gif",
        is_animated=True,
    )
    static_png = MediaAttachment(
        mime_type="image/png",
        data=b"pngdata",
        display_name="screen.png",
        is_animated=False,
    )
    client = FakeLLMClient(responses=[LLMResponse(text="送信完了")])
    logs: list[tuple[str, str | None]] = []
    agent = ChatAgent(client=client, tools=[])

    res = agent.process_prompt(
        "アニメーションを確認して",
        attachments=[animated_gif, static_png],
        on_log_append=lambda msg, category=None: logs.append((msg, category)),
    )

    assert res.aborted is False
    assert res.response_text == "送信完了"
    assert len(client.generate_calls) == 1
    warning_logs = [msg for msg, cat in logs if cat == AgentLogCategory.WARNING]
    assert any("アニメーション GIF" in msg and "sample.gif" in msg for msg in warning_logs)
    assert all("screen.png" not in msg for msg in warning_logs)


def test_agent_process_prompt_api_error_with_attachment_aborts_without_fallback():
    """
    添付付き送信で初回 API エラーが発生した場合、サイレントにテキストのみ再送せず中断し、
    履歴のロール構造を壊さずに添付バイナリを除去してテキスト注記へ置換すること
    """
    attachment = MediaAttachment(
        mime_type="application/pdf",
        data=b"pdfdata",
        display_name="spec.pdf",
    )
    client = FakeLLMClient(
        responses=[ValueError("400 INVALID_ARGUMENT: mime type is not supported")]
    )
    agent = ChatAgent(client=client, tools=[])

    res = agent.process_prompt(
        "仕様書を確認して",
        attachments=[attachment],
        on_log_append=lambda _: None,
    )

    assert res.aborted is True
    assert res.turn.aborted is True
    assert res.turn.tool_call_count == 0
    assert "APIリクエストエラー" in res.response_text
    # 添付を落としたテキストのみの再送は行われないこと
    assert len(client.generate_calls) == 1
    assert client.generate_calls[0].messages[0].attachments == (attachment,)

    # 中断ターン自体は記録しつつ、履歴内の添付バイナリは除去されテキスト注記のみ残ること
    assert res.turn.attachments == ()
    assert res.turn.total_attachment_bytes == 0
    assert agent.session.history.total_attachment_bytes == 0

    flat = agent.session.history.to_contents()
    assert [m.role for m in flat] == ["user", "assistant"]
    assert flat[0].attachments == ()
    assert "仕様書を確認して" in flat[0].text
    assert "[添付送信中断: spec.pdf (application/pdf, 7B)]" in flat[0].text
    assert "一時中断しました" in flat[1].text


def test_agent_initial_api_error_removes_attachment_binary_and_allows_resend():
    """
    10MB 添付の初回 API エラー中断後、履歴内バイナリが除去されるため、
    同じ 10MB 添付の再送が 15MB 上限の二重計上で拒否されず正常送信できること
    """
    attachment = MediaAttachment(
        mime_type="application/pdf",
        data=b"p" * (10 * 1024 * 1024),
        display_name="spec.pdf",
    )
    client = FakeLLMClient(
        responses=[
            ValueError("400 INVALID_ARGUMENT: pdf is not supported"),
            LLMResponse(text="再送に成功しました。"),
        ]
    )
    agent = ChatAgent(client=client, tools=[])

    res1 = agent.process_prompt(
        "仕様書を確認して",
        attachments=[attachment],
        on_log_append=lambda _: None,
    )
    assert res1.aborted is True
    assert res1.turn.tool_call_count == 0
    assert res1.turn.attachments == ()
    assert agent.session.history.total_attachment_bytes == 0

    flat_after_error = agent.session.history.to_contents()
    assert [m.role for m in flat_after_error] == ["user", "assistant"]
    assert flat_after_error[0].attachments == ()
    assert "[添付送信中断: spec.pdf (application/pdf, 10MB)]" in flat_after_error[0].text

    # 同じ 10MB 添付を再送しても AttachmentSizeLimitError にならず正常送信できること
    res2 = agent.process_prompt(
        "仕様書を確認して",
        attachments=[attachment],
        on_log_append=lambda _: None,
    )
    assert res2.aborted is False
    assert res2.response_text == "再送に成功しました。"
    assert res2.turn.attachments == (attachment,)
    assert agent.session.history.total_attachment_bytes == attachment.size_bytes
    assert len(client.generate_calls) == 2
    # 再送リクエストには過去ターンの注記（添付なし）と今回の添付のみが含まれること
    second_request_messages = client.generate_calls[1].messages
    assert second_request_messages[0].attachments == ()
    assert second_request_messages[-1].attachments == (attachment,)


def test_agent_initial_api_error_with_empty_prompt_records_note_only():
    """
    本文が空で添付のみ送信した初回 API エラー中断時、履歴のユーザーメッセージ本文は
    添付注記のみとなり、添付バイナリが残らないこと
    """
    attachment = MediaAttachment(
        mime_type="image/png",
        data=b"pngdata",
        display_name="screen.png",
        width=100,
        height=50,
    )
    client = FakeLLMClient(
        responses=[ValueError("400 INVALID_ARGUMENT: image is not supported")]
    )
    agent = ChatAgent(client=client, tools=[])

    res = agent.process_prompt(
        "",
        attachments=[attachment],
        on_log_append=lambda _: None,
    )

    assert res.aborted is True
    assert res.turn.tool_call_count == 0
    assert agent.session.history.total_attachment_bytes == 0

    flat = agent.session.history.to_contents()
    assert [m.role for m in flat] == ["user", "assistant"]
    assert flat[0].attachments == ()
    assert flat[0].text == "[添付送信中断: screen.png (image/png, 7B, 100×50)]"


def test_agent_text_followup_after_initial_attachment_error_sends_no_binary():
    """
    初回 API エラー中断後に通常テキスト質問を続けた場合、
    リクエスト内に添付バイナリが一切残らず正常送信できること
    """
    attachment = MediaAttachment(
        mime_type="application/pdf",
        data=b"pdfdata",
        display_name="spec.pdf",
    )
    client = FakeLLMClient(
        responses=[
            ValueError("400 INVALID_ARGUMENT: pdf is not supported"),
            LLMResponse(text="通常のテキスト応答です。"),
        ]
    )
    agent = ChatAgent(client=client, tools=[])

    res1 = agent.process_prompt(
        "仕様書を確認して",
        attachments=[attachment],
        on_log_append=lambda _: None,
    )
    assert res1.aborted is True

    res2 = agent.process_prompt("通常の質問です", on_log_append=lambda _: None)
    assert res2.aborted is False
    assert res2.response_text == "通常のテキスト応答です。"
    assert len(client.generate_calls) == 2
    assert all(
        message.attachments == ()
        for message in client.generate_calls[1].messages
    )


def test_agent_tool_executed_then_api_error_retains_attachment_binary():
    """
    初回リクエストが受理されてツール実行後（total_tool_calls > 0）に API エラー中断した場合は、
    文脈整合性のため履歴内の添付バイナリが引き続き保持されること
    """
    def sample_tool(file_name: str) -> str:
        return f"Created {file_name}"

    attachment = MediaAttachment(
        mime_type="application/pdf",
        data=b"pdfdata",
        display_name="spec.pdf",
    )
    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="sample_tool",
                        arguments={"file_name": "example.txt"},
                    )
                ]
            ),
            RuntimeError("503 Service Unavailable"),
        ]
    )
    agent = ChatAgent(client=client, tools=[sample_tool])

    res = agent.process_prompt(
        "example.txt を作成して",
        attachments=[attachment],
        on_log_append=lambda _: None,
    )

    assert res.aborted is True
    assert res.turn.tool_call_count == 1
    assert res.turn.attachments == (attachment,)
    assert agent.session.history.total_attachment_bytes == attachment.size_bytes

    flat = agent.session.history.to_contents()
    assert [m.role for m in flat] == ["user", "assistant", "tool", "assistant"]
    assert flat[0].attachments == (attachment,)
    assert flat[0].text == "example.txt を作成して"
    assert "[添付送信中断" not in flat[0].text


def test_agent_process_prompt_async_passes_attachments():
    """process_prompt_async が添付を同期版へ引き継ぎ、履歴へ反映すること"""
    attachment = MediaAttachment(
        mime_type="image/png",
        data=b"async-img",
        display_name="async.png",
    )
    client = FakeLLMClient(responses=[LLMResponse(text="非同期完了")])
    agent = ChatAgent(client=client, tools=[])
    done = threading.Event()

    agent.process_prompt_async(
        "",
        on_log_append=lambda _: None,
        on_finished=done.set,
        attachments=[attachment],
    )

    assert done.wait(timeout=5.0)
    assert agent.session.history.total_attachment_bytes == attachment.size_bytes
    assert agent.session.history.turns[0].attachments == (attachment,)


def test_format_tool_call_log_and_unknown_tool_graceful_handling():
    """
    ツール呼び出しログの巨大引数省略が機能し、
    万一AIが未登録のツール名を呼び出しても StopIteration を起こさずエラー結果を返して回復すること
    """
    huge_text = "A" * 5000 + "\n" + "B" * 5000
    log_str = ChatAgent._format_tool_call_log(
        "write_file",
        {"file_path": "main.py", "content": huge_text, "items": [1, 2, 3, 4, 5, 6, 7]},
    )
    assert "Tool call: write_file" in log_str
    assert "file_path='main.py'" in log_str
    assert "10001文字/2行" in log_str
    assert "7件:" in log_str
    assert len(log_str) < 350

    client = FakeLLMClient(
        responses=[
            LLMResponse(tool_calls=[ToolCall(name="non_existent_tool", arguments={})]),
            LLMResponse(text="利用可能なツールを確認して回答します。"),
        ]
    )
    agent = ChatAgent(client=client, tools=[])
    res = agent.process_prompt("テスト", on_log_append=lambda _: None)
    assert res.response_text == "利用可能なツールを確認して回答します。"
    assert res.turn.contents[2].role == "tool"
    func_resp = str(res.turn.contents[2].tool_results[0].result)
    assert "[ERROR]" in func_resp and "non_existent_tool" in func_resp


def test_agent_loop_with_ask_user_and_abort_preserves_pair_integrity(tmp_path):
    """
    エージェントループ内での ask_user 正常対話フローと、
    Abort発生時（複数tool_callがあるケースを含む）にペア整合性を保って安全に停止すること
    """
    # 1. 正常な ask_user -> 最終回答フロー
    client1 = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="ask_user",
                        arguments={
                            "question": "pytestが見つかりません。どうしますか？",
                            "options": ["仮想環境を探す", "スキップする"],
                            "context": "サンドボックス内で pytest が未インストールでした。",
                        },
                        id="call_ask_1",
                    )
                ]
            ),
            LLMResponse(text="ご指示通りテスト実行をスキップして完了とします。"),
        ]
    )

    proj = Project(str(tmp_path), ask_user_callback=lambda q, opts, ctx: "スキップする")
    agent = ChatAgent(
        client=client1,
        tools=proj.agent_tools(),
        on_prompt_start=proj.on_prompt_start,
        on_prompt_end=proj.on_prompt_end,
    )
    res1 = agent.process_prompt("テストを実行して", on_log_append=lambda _: None)

    flat_contents = agent.session.history.to_contents()
    assert len(flat_contents) == 4
    assert flat_contents[2].role == "tool"
    assert flat_contents[2].tool_results[0].name == "ask_user"
    assert flat_contents[2].tool_results[0].result == "スキップする"
    assert flat_contents[2].tool_results[0].call_id == "call_ask_1"
    assert res1.response_text == "ご指示通りテスト実行をスキップして完了とします。"

    # 2. 複数ツール呼び出しの1つ目で Abort が発生した場合、後続呼び出しにもスキップ応答が記録され末尾が assistant で閉じられること
    client_abort = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="write_file",
                        arguments={"file_path": "a.py", "content": "1"},
                        id="c_a",
                    ),
                    ToolCall(
                        name="write_file",
                        arguments={"file_path": "b.py", "content": "2"},
                        id="c_b",
                    ),
                ]
            )
        ]
    )
    proj_abort = Project(str(tmp_path), require_approval=True, approval_callback=lambda _: "a")
    agent_abort = ChatAgent(client=client_abort, tools=proj_abort.agent_tools())

    res_abort = agent_abort.process_prompt("a.pyとb.pyを作って", on_log_append=lambda _: None)
    assert res_abort.aborted is True
    abort_contents = agent_abort.session.history.to_contents()
    assert len(abort_contents) == 5
    assert abort_contents[2].role == "tool"
    assert "[ABORTED]" in str(abort_contents[2].tool_results[0].result)
    assert abort_contents[2].tool_results[0].call_id == "c_a"
    assert abort_contents[3].role == "tool"
    assert "[ABORTED]" in str(abort_contents[3].tool_results[0].result)
    assert abort_contents[3].tool_results[0].call_id == "c_b"
    assert abort_contents[4].role == "assistant"
    assert "作業の強制中止" in abort_contents[4].text


def test_agent_iteration_limit_continue_and_abort():
    """
    連続ツール呼び出しが max_iterations に達した際、
    on_iteration_limit が True を返せば追加ループを継続し、False を返せば未完ループをロールバックして閉じること
    """
    noop_tool = lambda: "ok"
    noop_tool.__name__ = "noop_tool"

    resp_fc = LLMResponse(tool_calls=[ToolCall(name="noop_tool", arguments={})])
    resp_final = LLMResponse(text="追加ループで完了しました。")

    # 1. 継続 (True, 2)
    client_cont = FakeLLMClient(responses=[resp_fc, resp_final])
    agent_cont = ChatAgent(
        client=client_cont,
        tools=[noop_tool],
        max_iterations=1,
        on_iteration_limit=lambda: (True, 2),
    )
    res_cont = agent_cont.process_prompt("継続テスト", on_log_append=lambda _: None)
    assert res_cont.aborted is False
    assert res_cont.response_text == "追加ループで完了しました。"

    # 2. 中断 (False, 0) -> 途中のツール履歴がロールバックされ [user, assistant(中断)] の2メッセージとなること
    client_stop = FakeLLMClient(responses=[resp_fc])
    agent_stop = ChatAgent(
        client=client_stop,
        tools=[noop_tool],
        max_iterations=1,
        on_iteration_limit=lambda: (False, 0),
    )
    res_stop = agent_stop.process_prompt("中断テスト", on_log_append=lambda _: None)
    assert res_stop.aborted is True
    stop_contents = agent_stop.session.history.to_contents()
    assert len(stop_contents) == 2
    assert stop_contents[0].role == "user"
    assert stop_contents[1].role == "assistant"
    assert "今回の処理を中断しました" in stop_contents[1].text


def test_process_prompt_server_error_preserves_executed_tools_and_turn_integrity():
    """
    ツール実行後に通信エラーが発生して中断した場合、
    実行済みツール結果を保持し、末尾に assistant の中断メッセージを補完して次回プロンプトも正常継続できること
    """
    def sample_tool(file_name: str):
        return f"Created {file_name}"

    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="sample_tool",
                        arguments={"file_name": "example.txt"},
                    )
                ]
            ),
            RuntimeError("503 Service Unavailable"),
        ]
    )

    agent = ChatAgent(client=client, tools=[sample_tool])
    res_err = agent.process_prompt("example.txt を作成して", on_log_append=lambda _: None)
    assert res_err.aborted is True

    flat1 = agent.session.history.to_contents()
    assert len(flat1) == 4
    assert flat1[2].role == "tool"
    assert flat1[2].tool_results[0].result == "Created example.txt"
    assert flat1[3].role == "assistant"
    assert "一時中断しました" in flat1[3].text

    # 次ターンで「続けてください」と送信した際にロール不整合を起こさず継続できること
    client.queue_response(LLMResponse(text="作業を完了しました！"))

    res_ok = agent.process_prompt("続けてください", on_log_append=lambda _: None)
    assert res_ok.response_text == "作業を完了しました！"
    assert agent.session.history.message_count == 6


def test_process_prompt_non_retryable_api_error_surfaces_error_detail():
    """
    400 Bad Request 等の非リトライ対象 API エラー発生時、
    「APIリクエストエラー」と実際の例外型・エラー詳細がログおよび中断応答に出力されること
    """

    def sample_tool() -> str:
        return "2026-12-09"

    client = FakeLLMClient(
        responses=[
            LLMResponse(tool_calls=[ToolCall(name="sample_tool", arguments={}, id="call_1")]),
            ValueError("Error code: 400 - Function call is missing a thought_signature"),
        ]
    )
    logs: list[tuple[str, str | None]] = []
    agent = ChatAgent(client=client, tools=[sample_tool])

    res = agent.process_prompt(
        "日付を教えて",
        on_log_append=lambda msg, category=None: logs.append((msg, category)),
    )

    assert res.aborted is True
    assert "APIリクエストエラーが発生したため、処理を一時中断しました。" in res.response_text
    assert "ValueError: Error code: 400 - Function call is missing a thought_signature" in res.response_text

    warning_logs = [msg for msg, cat in logs if cat == AgentLogCategory.WARNING]
    assert any("APIリクエストエラー" in msg and "thought_signature" in msg for msg in warning_logs)


def test_chat_agent_token_usage_integration():
    """ツールループ実行時のコンテキスト量・累積トークン量集計と ChatSession.reset 連携が正しく機能すること"""
    def dummy_tool(x: int) -> int:
        return x + 1

    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[ToolCall(name="dummy_tool", arguments={"x": 10})],
                usage=TokenUsage(
                    prompt_tokens=1200,
                    completion_tokens=80,
                    thoughts_tokens=200,
                    cached_tokens=500,
                    total_tokens=1480,
                ),
            ),
            LLMResponse(
                text="結果は11です。",
                usage=TokenUsage(
                    prompt_tokens=1500,
                    completion_tokens=120,
                    thoughts_tokens=100,
                    cached_tokens=500,
                    total_tokens=0,
                ),
            ),
        ]
    )

    session = ChatSession()
    agent = ChatAgent(client=client, tools=[dummy_tool], session=session)
    agent.process_prompt("10に1を足して", on_log_append=lambda _: None)

    usage = agent.get_token_usage()
    assert usage["last_prompt_tokens"] == 1500
    assert usage["cumulative_total_tokens"] == 1480 + 1720
    assert usage["chat_api_calls"] == 2
    assert usage["chat_history_messages"] == 4

    summary = session.reset(token_tracker=client.token_tracker)
    assert summary["cleared_messages"] == 4
    assert summary["previous_context_tokens"] == 1500
    assert agent.get_token_usage()["last_prompt_tokens"] == 0


def test_chat_agent_evaluates_dynamic_tools_and_prompts_mid_loop():
    """
    1回の process_prompt ループの途中でツール追加やシステムプロンプト変更が発生した際、
    直後のイテレーションのリクエスト config（tools / system_instruction）に即時反映されること
    """
    registry = ToolRegistry()
    provider = StaticToolProvider(registry=registry)
    dynamic_rule = {"text": ""}

    def target_work_tool() -> str:
        return "work_done"

    def enable_special_mode() -> str:
        registry.register_functions([target_work_tool], toolset_name="special")
        dynamic_rule["text"] = "【動的追加ルール】target_work_tool を使用可能です。"
        return "activated"

    provider.register_extra_tools([enable_special_mode])
    composer = SystemPromptComposer(
        base_instruction="初期ルール",
        tool_provider=provider,
        extra_sections=[lambda: dynamic_rule["text"]],
    )

    # イテレーション1: enable_special_mode -> イテレーション2: 追加された target_work_tool -> イテレーション3: 完了
    client = FakeLLMClient(
        responses=[
            LLMResponse(tool_calls=[ToolCall(name="enable_special_mode", arguments={})]),
            LLMResponse(tool_calls=[ToolCall(name="target_work_tool", arguments={})]),
            LLMResponse(text="動的ツールを用いて完了しました。"),
        ]
    )

    agent = ChatAgent(
        client=client,
        tool_provider=provider,
        prompt_composer=composer,
    )
    res = agent.process_prompt("動的モードで作業して", on_log_append=lambda _: None)
    assert res.response_text == "動的ツールを用いて完了しました。"

    assert len(client.generate_calls) == 3
    # 1回目のAPIコール時点では enable_special_mode のみ
    cfg1 = client.generate_calls[0].config
    assert cfg1 is not None
    assert [f.__name__ for f in cfg1.tools] == ["enable_special_mode"]
    assert "【動的追加ルール】" not in cfg1.system_instruction

    # 2回目のAPIコール時点では target_work_tool と動的ルールが即時反映されていること
    cfg2 = client.generate_calls[1].config
    assert cfg2 is not None
    assert "target_work_tool" in [f.__name__ for f in cfg2.tools]
    assert "【動的追加ルール】" in cfg2.system_instruction


def test_agent_loop_recovers_from_tool_call_parse_error_without_executing_tool():
    """
    ToolCall.parse_error が設定されている場合、ツール実行や承認・実行回数加算を行わず
    [ERROR] ツール結果を返却して同一ターン内の他ツール呼び出しおよび次ループでの再試行を継続できること
    """
    executed_log: list[str] = []

    def ok_tool(name: str) -> str:
        executed_log.append(f"ok:{name}")
        return f"hello {name}"

    def bad_target_tool(path: str) -> str:
        executed_log.append(f"bad:{path}")
        return "should not run"

    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="bad_target_tool",
                        arguments={},
                        id="call_bad_1",
                        parse_error="Expecting ',' delimiter: line 1 column 20",
                    ),
                    ToolCall(
                        name="ok_tool",
                        arguments={"name": "world"},
                        id="call_ok_1",
                    ),
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="bad_target_tool",
                        arguments={"path": "fixed.py"},
                        id="call_retry_1",
                    ),
                ]
            ),
            LLMResponse(text="修正して再試行し完了しました。"),
        ]
    )

    logs: list[tuple[str, str | None]] = []
    agent = ChatAgent(client=client, tools=[ok_tool, bad_target_tool])
    res = agent.process_prompt(
        "ツールを実行して",
        on_log_append=lambda msg, category=None: logs.append((msg, category)),
    )

    assert res.aborted is False
    assert res.response_text == "修正して再試行し完了しました。"
    # 1回目の bad_target_tool は実行されず、ok_tool と2回目の再試行のみ実行されること
    assert executed_log == ["ok:world", "bad:fixed.py"]
    assert res.turn.tool_call_count == 2

    # 警告ログにパースエラーが出力されていること
    warning_logs = [msg for msg, cat in logs if cat == AgentLogCategory.WARNING]
    assert any("bad_target_tool" in msg and "parse error" in msg.lower() for msg in warning_logs)

    # 履歴上の tool_result にエラー案内と call_id が保存され、再試行のモデル呼び出しへ渡っていること
    contents = res.turn.contents
    assert contents[2].role == "tool"
    err_tr = contents[2].tool_results[0]
    assert err_tr.name == "bad_target_tool"
    assert err_tr.call_id == "call_bad_1"
    assert "[ERROR]" in str(err_tr.result)
    assert "JSON" in str(err_tr.result)

    assert contents[3].role == "tool"
    assert contents[3].tool_results[0].call_id == "call_ok_1"
    assert contents[3].tool_results[0].result == "hello world"


def test_chat_agent_thinking_level_propagation_and_setter():
    """
    ChatAgent の初期 thinking_level および set_thinking_level() による変更が
    GenerationConfig へ伝播すること（既定値は "auto"）
    """
    client = FakeLLMClient(
        responses=[
            LLMResponse(text="1回目"),
            LLMResponse(text="2回目"),
            LLMResponse(text="3回目"),
        ]
    )
    agent = ChatAgent(client=client, tools=[], thinking_level="high")
    assert agent.thinking_level == "high"

    agent.process_prompt("1回目", on_log_append=lambda _: None)
    assert client.generate_calls[0].config is not None
    assert client.generate_calls[0].config.thinking_level == "high"

    # 前後空白・大文字は正規化される
    agent.set_thinking_level("  LOW  ")
    assert agent.thinking_level == "low"
    agent.process_prompt("2回目", on_log_append=lambda _: None)
    assert client.generate_calls[1].config.thinking_level == "low"

    # 空文字は既定値 auto へフォールバックする
    agent.set_thinking_level("")
    assert agent.thinking_level == "auto"
    agent.process_prompt("3回目", on_log_append=lambda _: None)
    assert client.generate_calls[2].config.thinking_level == "auto"

    # 既定値は auto
    assert ChatAgent(client=FakeLLMClient(), tools=[]).thinking_level == "auto"


def test_chat_agent_aborts_on_explicit_thinking_level_api_error_preserving_tool_results():
    """
    明示 thinking_level 指定時の 400 API エラーで ChatAgent が処理を中断し、
    実行済みツール結果を保持したまま AgentLogCategory.WARNING で警告ログを出力すること
    """

    def sample_tool(file_name: str) -> str:
        return f"Created {file_name}"

    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="sample_tool",
                        arguments={"file_name": "example.txt"},
                        id="call_1",
                    )
                ]
            ),
            ValueError("400 INVALID_ARGUMENT: thinking_level is not supported"),
        ]
    )
    logs: list[tuple[str, str | None]] = []
    agent = ChatAgent(client=client, tools=[sample_tool], thinking_level="xhigh")

    res = agent.process_prompt(
        "example.txt を作成して",
        on_log_append=lambda msg, category=None: logs.append((msg, category)),
    )

    assert res.aborted is True
    assert "APIリクエストエラーが発生したため、処理を一時中断しました。" in res.response_text
    assert "thinking_level is not supported" in res.response_text
    assert res.turn.tool_call_count == 1

    # 実行済みツール結果が保持され、末尾が assistant の中断メッセージで閉じられること
    flat = agent.session.history.to_contents()
    assert len(flat) == 4
    assert flat[2].role == "tool"
    assert flat[2].tool_results[0].result == "Created example.txt"
    assert flat[3].role == "assistant"
    assert "一時中断しました" in flat[3].text

    # 警告ログが出力されていること
    warning_logs = [msg for msg, cat in logs if cat == AgentLogCategory.WARNING]
    assert any(
        "APIリクエストエラー" in msg and "thinking_level" in msg for msg in warning_logs
    )

    # 中断までの全 API 呼び出しで明示指定が維持されていること
    assert [call.config.thinking_level for call in client.generate_calls] == [
        "xhigh",
        "xhigh",
    ]


def test_chat_agent_default_sampling_empty_and_setter_propagation():
    """
    ChatAgent の既定 sampling が空であり、_build_generation_config() の 7 項目が
    すべて None であること（temperature=0.0 ハードコード撤廃の検証）、および
    ChatAgent(..., sampling=...)・set_sampling() が _build_generation_config() と
    client.generate() 呼び出しへ反映されること
    """
    client = FakeLLMClient(
        responses=[
            LLMResponse(text="1回目"),
            LLMResponse(text="2回目"),
            LLMResponse(text="3回目"),
            LLMResponse(text="4回目"),
        ]
    )
    agent = ChatAgent(client=client, tools=[])
    assert agent.sampling.is_empty is True

    default_cfg = agent._build_generation_config()
    assert default_cfg.temperature is None
    assert default_cfg.top_p is None
    assert default_cfg.top_k is None
    assert default_cfg.max_output_tokens is None
    assert default_cfg.presence_penalty is None
    assert default_cfg.frequency_penalty is None
    assert default_cfg.seed is None

    agent.process_prompt("1回目", on_log_append=lambda _: None)
    sent_default = client.generate_calls[0].config
    assert sent_default is not None
    assert sent_default.temperature is None
    assert sent_default.top_p is None
    assert sent_default.top_k is None
    assert sent_default.max_output_tokens is None
    assert sent_default.presence_penalty is None
    assert sent_default.frequency_penalty is None
    assert sent_default.seed is None

    # コンストラクタの sampling 引数が反映される
    sampling = SamplingConfig(
        temperature=0.6,
        top_p=0.95,
        top_k=20,
        max_output_tokens=8192,
        presence_penalty=0.4,
        frequency_penalty=-0.5,
        seed=42,
    )
    agent_with_sampling = ChatAgent(client=client, tools=[], sampling=sampling)
    assert agent_with_sampling.sampling == sampling

    built = agent_with_sampling._build_generation_config()
    assert built.temperature == 0.6
    assert built.top_p == 0.95
    assert built.top_k == 20
    assert built.max_output_tokens == 8192
    assert built.presence_penalty == 0.4
    assert built.frequency_penalty == -0.5
    assert built.seed == 42

    agent_with_sampling.process_prompt("2回目", on_log_append=lambda _: None)
    sent = client.generate_calls[1].config
    assert sent is not None
    assert sent.temperature == 0.6
    assert sent.top_p == 0.95
    assert sent.top_k == 20
    assert sent.max_output_tokens == 8192
    assert sent.presence_penalty == 0.4
    assert sent.frequency_penalty == -0.5
    assert sent.seed == 42

    # set_sampling() による差し替えが _build_generation_config() と generate() に反映される
    agent.set_sampling(SamplingConfig(temperature=1.0, seed=7))
    updated_cfg = agent._build_generation_config()
    assert updated_cfg.temperature == 1.0
    assert updated_cfg.seed == 7
    assert updated_cfg.top_p is None

    agent.process_prompt("3回目", on_log_append=lambda _: None)
    sent_updated = client.generate_calls[2].config
    assert sent_updated is not None
    assert sent_updated.temperature == 1.0
    assert sent_updated.seed == 7
    assert sent_updated.top_p is None

    # set_sampling(None) で全項目未指定へリセットされる
    agent.set_sampling(None)
    assert agent.sampling.is_empty is True
    agent.process_prompt("4回目", on_log_append=lambda _: None)
    sent_reset = client.generate_calls[3].config
    assert sent_reset is not None
    assert sent_reset.temperature is None
    assert sent_reset.seed is None


def test_agent_loop_recovers_from_unknown_keyword_argument():
    """
    AI が未知のキーワード引数でツールを呼び出してもターンが中断せず、
    [ERROR] と正しい引数仕様を受け取った AI が次イテレーションで引数を修正して
    再呼び出し・成功できること（FunctionCall/FunctionResponse ペア整合性も維持）
    """
    executed: list[str] = []

    def write_report(title: str, body: str) -> str:
        """レポートを保存します。"""
        executed.append(title)
        return f"saved: {title}"

    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="write_report",
                        arguments={
                            "title": "Q4",
                            "body": "summary...",
                            "content": "unknown-extra-kwarg",
                        },
                        id="c_bad_1",
                    )
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="write_report",
                        arguments={"title": "Q4", "body": "summary..."},
                        id="c_ok_1",
                    )
                ]
            ),
            LLMResponse(text="レポートを保存しました。"),
        ]
    )

    logs: list[tuple[str, str | None]] = []
    agent = ChatAgent(client=client, tools=[write_report])
    res = agent.process_prompt(
        "レポートを作って",
        on_log_append=lambda msg, category=None: logs.append((msg, category)),
    )

    assert res.aborted is False
    assert res.response_text == "レポートを保存しました。"
    # 引数誤りの初回呼び出しはツール本体に到達せず、修正後の再試行のみ実行されること
    assert executed == ["Q4"]

    contents = res.turn.contents
    assert [m.role for m in contents] == [
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
    ]
    err_tr = contents[2].tool_results[0]
    assert err_tr.name == "write_report" and err_tr.call_id == "c_bad_1"
    assert "[ERROR]" in str(err_tr.result)
    assert "unexpected keyword argument 'content'" in str(err_tr.result)
    assert "- title:" in str(err_tr.result) and "- body:" in str(err_tr.result)
    ok_tr = contents[4].tool_results[0]
    assert ok_tr.call_id == "c_ok_1"
    assert ok_tr.result == "saved: Q4"


def test_agent_loop_recovers_from_missing_required_argument():
    """
    AI が必須引数を欠落させてツールを呼び出してもターンが中断せず、
    [ERROR] と引数仕様を受けて正しい引数で再呼び出しし成功すること
    """
    executed: list[str] = []

    def send_message(channel: str, text: str) -> str:
        """メッセージ送信をシミュレートします。"""
        executed.append(f"{channel}:{text}")
        return f"sent to {channel}"

    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="send_message",
                        arguments={"channel": "dev"},
                        id="c_miss_1",
                    )
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="send_message",
                        arguments={"channel": "dev", "text": "hello"},
                        id="c_fix_1",
                    )
                ]
            ),
            LLMResponse(text="メッセージを送信しました。"),
        ]
    )

    agent = ChatAgent(client=client, tools=[send_message])
    res = agent.process_prompt("開発チャンネルにお知らせして", on_log_append=lambda _: None)

    assert res.aborted is False
    assert res.response_text == "メッセージを送信しました。"
    assert executed == ["dev:hello"]

    contents = res.turn.contents
    err_res = contents[2].tool_results[0]
    assert err_res.call_id == "c_miss_1"
    assert "[ERROR]" in str(err_res.result)
    assert "missing" in str(err_res.result) and "'text'" in str(err_res.result)
    assert "- channel:" in str(err_res.result) and "- text:" in str(err_res.result)
    assert contents[4].tool_results[0].result == "sent to dev"


def test_agent_loop_runtime_exception_fallback_keeps_turn_alive():
    """
    シグネチャは一致するがツール実行中に未捕捉例外（TypeError / OSError 等）が送出された場合、
    ターンが中断せず AgentLogCategory.WARNING ログ記録＋物理パス秘匿済みの [ERROR] 返却を行い、
    AI が後続のツール呼び出しと最終応答までリカバリできること
    """
    secret_path = "/srv/private-secret/project/config.json"

    def sum_values(values: list[int]) -> int:
        """リスト値を合計します（文字列が渡されると TypeError になります）。"""
        return sum(values)

    def fragile_load(path: str) -> str:
        """読み込み失敗を投げるシミュレートツール"""
        raise OSError(f"cannot read {secret_path}: denied")

    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="sum_values",
                        arguments={"values": "1,2,3"},
                        id="c_type_err",
                    )
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(name="fragile_load", arguments={"path": "a.txt"}, id="c_os_err")
                ]
            ),
            LLMResponse(text="エラーを確認して完了としました。"),
        ]
    )

    logs: list[tuple[str, str | None]] = []
    agent = ChatAgent(client=client, tools=[sum_values, fragile_load])
    res = agent.process_prompt(
        "値を合算して設定ファイルも読んで",
        on_log_append=lambda msg, category=None: logs.append((msg, category)),
    )

    # ターン全体は中断されず最終応答まで到達していること
    assert res.aborted is False
    assert res.response_text == "エラーを確認して完了としました。"

    contents = res.turn.contents
    assert [m.role for m in contents] == [
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
    ]

    type_err_tr = contents[2].tool_results[0]
    assert type_err_tr.call_id == "c_type_err"
    assert "[ERROR]" in str(type_err_tr.result)
    assert "TypeError" in str(type_err_tr.result)

    os_err_tr = contents[4].tool_results[0]
    assert os_err_tr.call_id == "c_os_err"
    assert "[ERROR]" in str(os_err_tr.result)
    assert "OSError" in str(os_err_tr.result)

    # ホストOS物理パスがツール結果・ログどちらにも露出しないこと
    for content_msg in contents:
        assert secret_path not in str(content_msg.tool_results)
    joined_logs = "\n".join(msg for msg, _ in logs)
    assert secret_path not in joined_logs
    assert "(物理パス省略)" in joined_logs

    # WARNING カテゴリでログが出力されていること（parse_error と整合した運用方針）
    warning_logs = [msg for msg, cat in logs if cat == AgentLogCategory.WARNING]
    assert any("sum_values" in msg and "TypeError" in msg for msg in warning_logs)
    assert any("fragile_load" in msg and "OSError" in msg for msg in warning_logs)


def test_agent_execution_aborted_still_forces_immediate_stop_with_remaining_fill():
    """
    ツールが AgentExecutionAborted を送出した場合、従来通り即中断され、
    残りのツール呼び出しには [ABORTED] 補完が行われ履歴が assistant の中止メッセージで閉じること
    （フォールバック捕捉の追加によって中断制御が壊れていないことの保証）
    """
    from gemio.core.exceptions import AgentExecutionAborted

    executed: list[str] = []

    def stopper(step: str) -> str:
        """1段階目で強制中止を投げるツール"""
        executed.append(step)
        if step == "one":
            raise AgentExecutionAborted("ユーザーによって作業の強制中止（Abort）が選択されました。")
        return f"done:{step}"

    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(name="stopper", arguments={"step": "one"}, id="c_a"),
                    ToolCall(name="stopper", arguments={"step": "two"}, id="c_b"),
                ]
            )
        ]
    )

    logs: list[tuple[str, str | None]] = []
    agent = ChatAgent(client=client, tools=[stopper])
    res = agent.process_prompt(
        "工程を進めて",
        on_log_append=lambda msg, category=None: logs.append((msg, category)),
    )

    assert res.aborted is True
    assert executed == ["one"]  # 2段階目は実行されないこと
    assert "作業の強制中止" in res.response_text

    contents = res.turn.contents
    assert contents[2].role == "tool"
    assert "[ABORTED]" in str(contents[2].tool_results[0].result)
    assert contents[2].tool_results[0].call_id == "c_a"
    assert contents[3].role == "tool"
    assert "[ABORTED]" in str(contents[3].tool_results[0].result)
    assert contents[3].tool_results[0].call_id == "c_b"
    assert contents[4].role == "assistant"
    assert "作業の強制中止" in contents[4].text

    assert any(cat == AgentLogCategory.ABORT for _, cat in logs)


def test_multi_tool_call_response_with_partial_argument_error_keeps_integrity():
    """
    同一レスポンス内の複数 ToolCall のうち一部が引数エラーでも、
    残りのツール呼び出しは正常実行され、FunctionCall/FunctionResponse のペアと
    ロール順（assistant → tool... → assistant）の整合性が保たれること
    """
    executed: list[str] = []

    def ok_tool(tag: str) -> str:
        """タグを記録します。"""
        executed.append(tag)
        return f"ok:{tag}"

    client = FakeLLMClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="ok_tool",
                        arguments={"tag": "x", "label": "unknown-extra-kwarg"},
                        id="c_err",
                    ),
                    ToolCall(name="ok_tool", arguments={"tag": "y"}, id="c_ok"),
                ]
            ),
            LLMResponse(text="両方の処理が完了しました。"),
        ]
    )

    agent = ChatAgent(client=client, tools=[ok_tool])
    res = agent.process_prompt("2つの処理を実行して", on_log_append=lambda _: None)

    assert res.aborted is False
    assert res.response_text == "両方の処理が完了しました。"
    # 引数エラーの呼び出しは本体に到達せず、正しい方のみ実行されること
    assert executed == ["y"]

    contents = res.turn.contents
    assert [m.role for m in contents] == ["user", "assistant", "tool", "tool", "assistant"]
    assert [tc.id for tc in contents[1].tool_calls] == ["c_err", "c_ok"]

    err_tr = contents[2].tool_results[0]
    assert err_tr.name == "ok_tool" and err_tr.call_id == "c_err"
    assert "[ERROR]" in str(err_tr.result)
    assert "unexpected keyword argument 'label'" in str(err_tr.result)
    assert "- tag:" in str(err_tr.result)

    ok_tr = contents[3].tool_results[0]
    assert ok_tr.call_id == "c_ok"
    assert ok_tr.result == "ok:y"
    assert contents[4].role == "assistant"
