"""
通常対話および Function Calling（ローカルツール実行）ループを担当する ChatAgent モジュール。
"""

from dataclasses import dataclass
import inspect
import threading
from typing import Any, Callable, Sequence

from gemio.core.context.history import ChatTurn
from gemio.core.context.session import ChatSession
from gemio.core.exceptions import AgentExecutionAborted, AttachmentSizeLimitError
from gemio.core.llm_client import LLMClient
from gemio.core.llm_types import (
    ChatMessage,
    GenerationConfig,
    LLMResponse,
    MediaAttachment,
    SamplingConfig,
)
from gemio.core.media import (
    MAX_REQUEST_ATTACHMENTS_BYTES,
    format_byte_size,
)
from gemio.core.models import (
    DEFAULT_THINKING_LEVEL,
    AgentLogCategory,
    get_now_time_text,
)
from gemio.core.prompts import SystemPromptComposer
from gemio.core.tools.context import (
    ToolRuntimeContext,
    bind_tool_context,
    reset_tool_context,
)
from gemio.core.tools.registry import (
    StaticToolProvider,
    ToolProvider,
    format_tool_execution_error,
)


def emit_agent_log(
    callback: Callable | None,
    message: str,
    category: str,
) -> None:
    """
    ログ出力コールバックを呼び出します。
    コールバックがキーワード引数 `category` を受け取れる場合は明示的なログ種別を渡し、
    1引数のみのコールバック（list.append や簡易ラムダ等）の場合は文字列のみを渡します。
    """
    if callback is None:
        return
    accepts_category = False
    try:
        sig = inspect.signature(callback)
        params = sig.parameters
        if "category" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            accepts_category = True
    except (TypeError, ValueError):
        accepts_category = False

    if accepts_category:
        callback(message, category=category)
    else:
        callback(message)


@dataclass
class ChatTurnResult:
    """1回のプロンプト対話処理の完了結果を表すデータクラス。"""

    response_text: str
    turn: ChatTurn
    aborted: bool = False


class ChatAgent:
    """
    LLMClient、ChatSession、ToolProvider、および SystemPromptComposer を用いて、
    AIとの対話およびローカルツール呼び出しループを実行するクラス。
    各イテレーション先頭でプロンプトと有効ツールを動的評価するため、ループ中のスキル有効化や
    ツール追加が直後のターンから即座に反映されます。
    """

    def __init__(
        self,
        client: LLMClient,
        tools: list[Callable] | None = None,
        system_instruction: str = "",
        session: ChatSession | None = None,
        *,
        tool_provider: ToolProvider | None = None,
        prompt_composer: SystemPromptComposer | None = None,
        max_iterations: int = 10,
        on_iteration_limit: Callable[[], tuple[bool, int]] | None = None,
        on_prompt_start: Callable[[], None] | None = None,
        on_prompt_end: Callable[[], None] | None = None,
        thinking_level: str = DEFAULT_THINKING_LEVEL,
        sampling: SamplingConfig | None = None,
    ) -> None:
        self.client: LLMClient = client
        self.tool_provider: ToolProvider = tool_provider or StaticToolProvider.from_functions(
            list(tools or [])
        )
        self.prompt_composer: SystemPromptComposer = prompt_composer or SystemPromptComposer(
            base_instruction=system_instruction,
            tool_provider=self.tool_provider,
        )
        if self.prompt_composer.tool_provider is None:
            self.prompt_composer.tool_provider = self.tool_provider

        self.session: ChatSession = session or ChatSession()
        self.max_iterations: int = max_iterations
        self.on_iteration_limit = on_iteration_limit
        self.on_prompt_start = on_prompt_start
        self.on_prompt_end = on_prompt_end
        self.thinking_level: str = self._normalize_thinking_level(thinking_level)
        self.sampling: SamplingConfig = (
            sampling if sampling is not None else SamplingConfig()
        )

    @staticmethod
    def _normalize_thinking_level(level: str | None) -> str:
        """思考の深度指定値を前後空白除去・小文字化し、未指定時は既定値へフォールバックします。"""
        if not isinstance(level, str):
            return DEFAULT_THINKING_LEVEL
        cleaned = level.strip().lower()
        return cleaned or DEFAULT_THINKING_LEVEL

    def set_thinking_level(self, level: str) -> None:
        """
        思考の深度（Thinking Depth）を設定します。

        値の検証（プリセット外・プロバイダ非対応値の拒否）は設定層および境界クライアントで
        行うため、ここでは前後空白除去・小文字化のみを行います。

        Args:
            level: 設定する深度プリセット（例: "high"）。`None` / 空文字は既定値 "auto" になります。
        """
        self.thinking_level = self._normalize_thinking_level(level)

    def set_sampling(self, sampling: SamplingConfig | None) -> None:
        """
        推論サンプリング・生成パラメータ設定を差し替えます。

        Args:
            sampling: 新しいサンプリング設定。`None` 指定時は全項目未指定の
                `SamplingConfig()` へリセットします。
        """
        self.sampling = sampling if sampling is not None else SamplingConfig()

    @property
    def tools(self) -> list[Callable]:
        """現在有効化されているツール関数のリストを返します。"""
        return self.tool_provider.get_active_tools()

    @property
    def instruction(self) -> str:
        """現在の状態で合成されたシステムインストラクション文字列を返します。"""
        return self.prompt_composer.compose()

    def _build_generation_config(self) -> GenerationConfig:
        """現在のイテレーション時点におけるシステムインストラクション・有効ツール・Thinking設定・サンプリング設定から中立生成設定を構築します。"""
        return GenerationConfig(
            system_instruction=self.prompt_composer.compose(),
            tools=tuple(self.tool_provider.get_active_tools()),
            temperature=self.sampling.temperature,
            response_mime_type="text/plain",
            include_thoughts=self.client.supports_thinking(),
            thinking_level=self.thinking_level,
            disable_automatic_function_calling=True,
            max_output_tokens=self.sampling.max_output_tokens,
            top_p=self.sampling.top_p,
            top_k=self.sampling.top_k,
            presence_penalty=self.sampling.presence_penalty,
            frequency_penalty=self.sampling.frequency_penalty,
            seed=self.sampling.seed,
        )

    def get_token_usage(self) -> dict[str, int]:
        """現在のコンテキスト量・累積トークン量・履歴メッセージ数の辞書を返します。"""
        return self.client.token_tracker.get_snapshot(
            history_messages=self.session.history.message_count,
        )

    @staticmethod
    def _format_arg_value_for_log(key: str, value: Any, max_str_len: int = 80) -> str:
        """ツール呼び出しログ表示用に単一の引数値を整形し、巨大な文字列やコレクションを省略します。"""
        large_text_keys = {"content", "find_text", "replace_text", "patch_content", "data"}
        if isinstance(value, str):
            char_len = len(value)
            line_count = len(value.splitlines()) if value else 0
            single_line = value.replace("\r", "").replace("\n", "\\n")
            if key in large_text_keys or char_len > max_str_len or line_count > 2:
                snippet = single_line[:max_str_len]
                ellipsis_mark = "..." if len(single_line) > max_str_len else ""
                return f"[{char_len}文字/{line_count}行] '{snippet}{ellipsis_mark}'"
            return f"'{single_line}'"
        if isinstance(value, list):
            if len(value) > 5:
                preview_items = ", ".join(repr(x) for x in value[:5])
                return f"[{len(value)}件: {preview_items}, ...]"
            return repr(value)
        if isinstance(value, dict):
            return f"{{...({len(value)} keys)}}"
        return repr(value)

    @classmethod
    def _format_tool_call_log(cls, func_name: str, func_args: dict[str, Any] | None) -> str:
        """ツール呼び出しの名称と主要引数を、巨大データを省略した分かりやすい形式でフォーマットします。"""
        if not func_args:
            return f"Tool call: {func_name}"
        formatted_pairs = [
            f"{k}={cls._format_arg_value_for_log(k, v)}"
            for k, v in func_args.items()
        ]
        args_str = ", ".join(formatted_pairs)
        return f"Tool call: {func_name} ({args_str})"

    @staticmethod
    def _extract_thoughts(response: LLMResponse) -> list[str]:
        """レスポンス内に思考テキストが含まれていれば抽出します。"""
        return [t.strip() for t in response.thoughts if t.strip()]

    @staticmethod
    def _format_api_error_detail(err: Exception, max_chars: int = 500) -> str:
        """API 例外の型名と概要メッセージを安全な長さに整形して返します。"""
        err_type = type(err).__name__
        raw_msg = " ".join(str(err).split())
        if not raw_msg:
            return err_type
        if len(raw_msg) > max_chars:
            raw_msg = raw_msg[:max_chars] + "..."
        return f"{err_type}: {raw_msg}"

    @staticmethod
    def _emit_turn_cancelled_log(on_log_append: Callable | None) -> str:
        """ユーザーによるターン中断メッセージを構築し、ABORT カテゴリでログ出力します。"""
        abort_text = (
            "🚨 【作業の強制中止】\n"
            "ユーザーによって現在のターンが中断されました。\n"
            "現在のエージェント作業ループを停止しました。次の指示を入力してください。"
        )
        emit_agent_log(
            on_log_append,
            f"{get_now_time_text()}\n{abort_text}",
            AgentLogCategory.ABORT,
        )
        return abort_text

    def _execute_agent_loop(
        self,
        max_iter: int,
        turn_contents: list[ChatMessage],
        turn_thoughts: list[str],
        on_log_append: Callable | None,
        tool_executor: Callable | None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[bool, str, int, bool, ChatMessage | None]:
        """
        AIモデルとの生成およびツール呼び出しループを実行します。

        Returns:
            (完了したか, 最終または中断応答テキスト, 実行ツール呼び出し数, 中断終了フラグ, 最終アシスタントメッセージ)
        """
        executed_calls = 0

        def on_retry_warn(warn_msg: str) -> None:
            emit_agent_log(on_log_append, warn_msg, AgentLogCategory.WARNING)

        for _ in range(max_iter):
            if cancel_event is not None and cancel_event.is_set():
                abort_text = self._emit_turn_cancelled_log(on_log_append)
                return True, abort_text, executed_calls, True, None

            request_contents = self.session.build_request_contents(
                pending_contents=turn_contents
            )
            config = self._build_generation_config()

            try:
                response = self.client.generate(
                    messages=request_contents,
                    config=config,
                    on_retry_warning=on_retry_warn,
                    usage_source="chat",
                )
            except Exception as err:
                if cancel_event is not None and cancel_event.is_set():
                    abort_text = self._emit_turn_cancelled_log(on_log_append)
                    return True, abort_text, executed_calls, True, None

                try:
                    is_retryable = self.client.is_retryable_error(err)
                except Exception:
                    is_retryable = False

                reason_line = (
                    "申し訳ありません。サーバー混雑または通信エラーが発生したため、処理を一時中断しました。"
                    if is_retryable
                    else "申し訳ありません。APIリクエストエラーが発生したため、処理を一時中断しました。"
                )
                err_detail = self._format_api_error_detail(err)
                error_text = (
                    f"{reason_line}\n"
                    f"エラー詳細: {err_detail}\n"
                    "直前までに実行されたツール結果（ファイルの作成・修正など）は保持されています。\n"
                    "作業を再開する場合は「続けてください」と入力するか、新しい指示を入力してください。"
                )
                emit_agent_log(
                    on_log_append,
                    f"{get_now_time_text()}\n{error_text}",
                    AgentLogCategory.WARNING,
                )
                return True, error_text, executed_calls, True, None

            if cancel_event is not None and cancel_event.is_set():
                abort_text = self._emit_turn_cancelled_log(on_log_append)
                return True, abort_text, executed_calls, True, None

            extracted_thoughts = self._extract_thoughts(response)
            if extracted_thoughts:
                turn_thoughts.extend(extracted_thoughts)
                thought_ts = get_now_time_text()
                for thought_text in extracted_thoughts:
                    emit_agent_log(
                        on_log_append,
                        f"{thought_ts}\n{thought_text}",
                        AgentLogCategory.THOUGHT,
                    )

            if response.tool_calls:
                assistant_msg = response.assistant_message or ChatMessage.assistant(
                    text=response.text,
                    tool_calls=response.tool_calls,
                    thoughts=response.thoughts,
                )
                turn_contents.append(assistant_msg)
                calls = list(response.tool_calls)

                for idx, tool_call in enumerate(calls):
                    func_name = tool_call.name
                    func_args = dict(tool_call.arguments)

                    if tool_call.parse_error:
                        if cancel_event is not None and cancel_event.is_set():
                            for remaining_call in calls[idx:]:
                                turn_contents.append(
                                    ChatMessage.tool_result(
                                        name=remaining_call.name,
                                        result="[ABORTED] 作業が強制中止されたためスキップされました。",
                                        call_id=remaining_call.id,
                                    )
                                )
                            abort_text = self._emit_turn_cancelled_log(on_log_append)
                            return True, abort_text, executed_calls, True, None

                        emit_agent_log(
                            on_log_append,
                            f"{get_now_time_text()}\nTool call parse error: {func_name} ({tool_call.parse_error})",
                            AgentLogCategory.WARNING,
                        )
                        turn_contents.append(
                            ChatMessage.tool_result(
                                name=func_name,
                                result=(
                                    f"[ERROR] ツール '{func_name}' の引数 JSON の解析に失敗しました"
                                    f"（{tool_call.parse_error}）。有効な JSON オブジェクト形式で再度呼び出してください。"
                                ),
                                call_id=tool_call.id,
                            )
                        )
                        continue

                    try:
                        if cancel_event is not None and cancel_event.is_set():
                            raise AgentExecutionAborted(
                                "ユーザーによって現在のターンが中断されました。"
                            )

                        executed_calls += 1
                        tool_log_msg = self._format_tool_call_log(func_name, func_args)
                        emit_agent_log(
                            on_log_append,
                            f"{get_now_time_text()}\n{tool_log_msg}",
                            AgentLogCategory.TOOL,
                        )

                        loop_ctx = ToolRuntimeContext(
                            cancel_event=cancel_event,
                            _log_callback=on_log_append,
                        )
                        ctx_token = bind_tool_context(loop_ctx)
                        try:
                            tool_result = self.tool_provider.execute(
                                func_name,
                                func_args,
                                executor=tool_executor,
                            )
                        finally:
                            reset_tool_context(ctx_token)
                    except AgentExecutionAborted as abort_err:
                        abort_reason = str(abort_err)
                        turn_contents.append(
                            ChatMessage.tool_result(
                                name=func_name,
                                result=f"[ABORTED] {abort_reason}",
                                call_id=tool_call.id,
                            )
                        )
                        for remaining_call in calls[idx + 1 :]:
                            turn_contents.append(
                                ChatMessage.tool_result(
                                    name=remaining_call.name,
                                    result="[ABORTED] 作業が強制中止されたためスキップされました。",
                                    call_id=remaining_call.id,
                                )
                            )
                        abort_text = (
                            f"🚨 【作業の強制中止】\n{abort_reason}\n"
                            "現在のエージェント作業ループを停止しました。次の指示を入力してください。"
                        )
                        emit_agent_log(
                            on_log_append,
                            f"{get_now_time_text()}\n{abort_text}",
                            AgentLogCategory.ABORT,
                        )
                        return True, abort_text, executed_calls, True, None

                    except Exception as tool_err:
                        # ツール実行中の予期しない例外（型誤りによる TypeError / ValueError 等）は
                        # ターン全体を中断せず [ERROR] ツール結果として AI に返して自己修正を促す。
                        # （AgentExecutionAborted は上記のハンドラで従来通り強制中止処理へ送る）
                        error_text = format_tool_execution_error(func_name, tool_err)
                        emit_agent_log(
                            on_log_append,
                            f"{get_now_time_text()}\n{error_text}",
                            AgentLogCategory.WARNING,
                        )
                        tool_result = error_text

                    turn_contents.append(
                        ChatMessage.tool_result(
                            name=func_name,
                            result=tool_result,
                            call_id=tool_call.id,
                        )
                    )

                    if cancel_event is not None and cancel_event.is_set():
                        for remaining_call in calls[idx + 1 :]:
                            turn_contents.append(
                                ChatMessage.tool_result(
                                    name=remaining_call.name,
                                    result="[ABORTED] 作業が強制中止されたためスキップされました。",
                                    call_id=remaining_call.id,
                                )
                            )
                        abort_text = self._emit_turn_cancelled_log(on_log_append)
                        return True, abort_text, executed_calls, True, None

                continue

            response_text = response.text or ""
            final_assistant_msg = response.assistant_message or ChatMessage.assistant(
                text=response_text,
                thoughts=response.thoughts,
            )
            emit_agent_log(
                on_log_append,
                f"{get_now_time_text()}\n{response_text}",
                AgentLogCategory.ASSISTANT,
            )
            return True, response_text, executed_calls, False, final_assistant_msg

        return False, "", executed_calls, False, None

    def process_prompt(
        self,
        prompt: str,
        on_log_append: Callable | None = None,
        tool_executor: Callable | None = None,
        on_iteration_limit: Callable[[], tuple[bool, int]] | None = None,
        *,
        attachments: Sequence[MediaAttachment] = (),
        cancel_event: threading.Event | None = None,
    ) -> ChatTurnResult:
        """
        ユーザーからのプロンプトを同期的に処理し、1つの ChatTurn として対話履歴に確定記録します。

        添付ファイルが指定された場合は、送信前に履歴内添付との合計サイズを検査し、
        上限超過時は API 呼び出しを行わず `AttachmentSizeLimitError` を送出します。
        """
        attachment_tuple = tuple(attachments or ())
        existing_bytes = self.session.history.total_attachment_bytes
        incoming_bytes = sum(att.size_bytes for att in attachment_tuple)
        if existing_bytes + incoming_bytes > MAX_REQUEST_ATTACHMENTS_BYTES:
            limit_label = format_byte_size(MAX_REQUEST_ATTACHMENTS_BYTES)
            raise AttachmentSizeLimitError(
                "添付ファイルの合計サイズが送信上限を超えています。"
                f"（履歴内の添付: {format_byte_size(existing_bytes)}, "
                f"今回の添付: {format_byte_size(incoming_bytes)}, "
                f"上限: {limit_label}）\n"
                "「/compact」で過去の添付を要約整理するか、添付を解除してから送信してください。"
            )

        self.tool_provider.on_prompt_start()

        if self.on_prompt_start is not None:
            self.on_prompt_start()

        created_at = get_now_time_text()
        user_log_text = prompt
        if attachment_tuple:
            attachment_notes = "\n".join(
                att.to_compaction_note() for att in attachment_tuple
            )
            user_log_text = (
                f"{prompt}\n{attachment_notes}" if prompt else attachment_notes
            )
        emit_agent_log(
            on_log_append,
            f"{created_at}\n{user_log_text}",
            AgentLogCategory.USER,
        )

        animated_names = [
            att.display_name for att in attachment_tuple if att.is_animated
        ]
        if animated_names:
            emit_agent_log(
                on_log_append,
                f"{created_at}\n"
                f"アニメーション GIF ({', '.join(animated_names)}) を検出しました。"
                "モデルやプロバイダによっては先頭フレームのみ処理されるか、"
                "エラーになる場合があります。",
                AgentLogCategory.WARNING,
            )

        user_content = ChatMessage.user(prompt, attachments=attachment_tuple)
        turn_contents: list[ChatMessage] = [user_content]
        turn_thoughts: list[str] = []
        total_tool_calls = 0
        aborted = False
        final_assistant_msg: ChatMessage | None = None

        try:
            completed, response_text, calls_cnt, aborted, final_assistant_msg = (
                self._execute_agent_loop(
                    self.max_iterations,
                    turn_contents,
                    turn_thoughts,
                    on_log_append,
                    tool_executor,
                    cancel_event=cancel_event,
                )
            )
            total_tool_calls += calls_cnt

            if not completed:
                limit_handler = on_iteration_limit or self.on_iteration_limit

                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        should_continue, extra_iterations = False, 0
                    elif limit_handler:
                        should_continue, extra_iterations = limit_handler()
                    else:
                        choice = (
                            input(
                                "処理を継続（追加ループ）しますか、それとも中断しますか？ [c: 継続 / a: 中断]: "
                            )
                            .strip()
                            .lower()
                        )
                        if choice in ["c", "continue", "y", "yes"]:
                            try:
                                add_more = input(
                                    "追加で何回ループを実行しますか？ (デフォルト: 10): "
                                ).strip()
                                extra_iterations = int(add_more) if add_more.isdigit() else 10
                            except Exception:
                                extra_iterations = 10
                            should_continue = True
                        elif choice in ["a", "abort", "n", "no", ""]:
                            should_continue = False
                            extra_iterations = 0
                        else:
                            print("'c' (継続) または 'a' (中断) を入力してください。")
                            continue

                    if should_continue:
                        emit_agent_log(
                            on_log_append,
                            f"-> ユーザーの指示により、追加で {extra_iterations} 回のループを実行します。\n",
                            AgentLogCategory.WARNING,
                        )
                        (
                            completed_extra,
                            response_text,
                            extra_calls,
                            aborted,
                            final_assistant_msg,
                        ) = self._execute_agent_loop(
                            extra_iterations,
                            turn_contents,
                            turn_thoughts,
                            on_log_append,
                            tool_executor,
                            cancel_event=cancel_event,
                        )
                        total_tool_calls += extra_calls
                        if completed_extra:
                            break
                    else:
                        emit_agent_log(
                            on_log_append,
                            "-> ユーザーによって処理が中断されました。\n",
                            AgentLogCategory.WARNING,
                        )
                        # 未完のツールループ経過をロールバックし、ユーザー発話と中断応答のみでクリーンに閉じる
                        turn_contents = [user_content]
                        response_text = (
                            "申し訳ありません。複雑すぎる処理または無限ループを検知したため、"
                            "今回の処理を中断しました。"
                        )
                        aborted = True
                        final_assistant_msg = None
                        break

            recorded_attachments = attachment_tuple
            if aborted and total_tool_calls == 0 and attachment_tuple:
                # 初回 API 呼び出し自体がモデルに受理されなかった場合、履歴内の添付バイナリを除去して
                # テキスト注記へ置換する（非対応添付の残留による連続エラー・再送時の上限二重計上を防止）。
                interrupted_notes = "\n".join(
                    f"[添付送信中断: {att.display_name} ({att.format_metadata()})]"
                    for att in attachment_tuple
                )
                interrupted_text = (
                    f"{prompt}\n{interrupted_notes}" if prompt else interrupted_notes
                )
                turn_contents[0] = ChatMessage.user(
                    interrupted_text,
                    attachments=(),
                )
                recorded_attachments = ()

            turn_contents.append(
                final_assistant_msg or ChatMessage.assistant(response_text)
            )
            turn = ChatTurn(
                turn_id=self.session.history.next_turn_id(),
                user_prompt=prompt,
                contents=turn_contents,
                assistant_response=response_text,
                thoughts=turn_thoughts,
                tool_call_count=total_tool_calls,
                aborted=aborted,
                created_at=created_at,
                attachments=recorded_attachments,
            )
            self.session.history.append_turn(turn)
            return ChatTurnResult(
                response_text=response_text,
                turn=turn,
                aborted=aborted,
            )
        finally:
            self.tool_provider.on_prompt_end()
            if self.on_prompt_end is not None:
                self.on_prompt_end()

    def process_prompt_async(
        self,
        prompt: str,
        on_log_append: Callable | None = None,
        on_finished: Callable[[], None] | None = None,
        tool_executor: Callable | None = None,
        on_iteration_limit: Callable[[], tuple[bool, int]] | None = None,
        *,
        attachments: Sequence[MediaAttachment] = (),
        cancel_event: threading.Event | None = None,
    ) -> None:
        """非同期（別スレッド）でプロンプトを処理します。"""

        def background_task() -> None:
            try:
                self.process_prompt(
                    prompt,
                    on_log_append=on_log_append,
                    tool_executor=tool_executor,
                    on_iteration_limit=on_iteration_limit,
                    attachments=attachments,
                    cancel_event=cancel_event,
                )
            finally:
                if on_finished:
                    on_finished()

        thread = threading.Thread(target=background_task, daemon=True)
        thread.start()
