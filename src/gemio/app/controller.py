"""
Gemio アプリケーション制御層の中核コントローラ（GemioController）モジュール。

UI フレームワーク（Textual 等）に一切依存せず、Project / DeveloperProject、
ToolRegistry / ToolProvider / ToolExecutionGuard、SkillManager、SystemPromptComposer、
LLMClient（デフォルト: GenAIClient）、ChatSession、ChatAgent、SecretStore、TOFU 信頼ストアの結線および
型付きユースケースAPIを提供します。
"""

import os
from pathlib import Path
import threading
from typing import Any, Callable

from gemio.app.callbacks import InteractionHandler
from gemio.app.config import AppConfig
from gemio.app.secrets import SecretStore, TrustStatus, TrustedProjectToolsStore
from gemio.app.state import (
    AttachmentDirectoryEntry,
    AttachmentDirectoryListing,
    AttachmentFileMetadata,
    SessionSnapshot,
    StagedAttachment,
)
from gemio.core.agent import ChatAgent, ChatTurnResult
from gemio.core.client import GenAIClient
from gemio.core.exceptions import AttachmentSizeLimitError
from gemio.core.llm_client import (
    LLMClient,
    TokenUsageTracker,
    is_loopback_base_url,
)
from gemio.core.llm_types import SamplingConfig
from gemio.core.mcp import (
    McpManager,
    McpServerStatus,
    McpSessionClient,
    redact_mcp_error_text,
)
from gemio.core.media import (
    MAX_REQUEST_ATTACHMENTS_BYTES,
    MAX_SINGLE_ATTACHMENT_BYTES,
    SUPPORTED_MEDIA_EXTENSIONS,
    build_media_attachment,
    detect_media_mime_type,
    extract_image_dimensions,
    format_byte_size,
    is_animated_gif,
)
from gemio.core.openai_client import OpenAICompatClient
from gemio.core.context import (
    ChatSession,
    ChatTurn,
    CompactionResult,
)
from gemio.core.models import (
    DEFAULT_THINKING_LEVEL,
    ModelInfo,
    get_fallback_model_catalog,
    normalize_thinking_level,
    resolve_model_name,
)
from gemio.core.prompts import SystemPromptComposer
from gemio.core.skills import SkillLoader, SkillManager, SkillSpec
from gemio.core.tools import (
    CircuitBreaker,
    DynamicToolsetProvider,
    ProjectToolCandidate,
    StaticToolProvider,
    ToolExecutionGuard,
    ToolProvider,
    ToolQuotaManager,
    ToolRegistry,
    Toolset,
    get_builtin_toolset,
    load_tool_candidate,
    load_user_toolsets,
    scan_project_tool_candidates,
)
from gemio.project import (
    APPROVAL_MODE_EDIT,
    APPROVAL_MODE_NORMAL,
    DeveloperProject,
    Project,
)

_UNSET = object()

#: ファイルピッカー等の軽量メタデータ取得で読み込む先頭バイト数（ファイル全体を常駐させない）。
ATTACHMENT_METADATA_HEADER_BYTES = 64 * 1024


class GemioController:
    """
    Gemio セッション全体の状態・エージェント実行・ツールガバナンス・中断制御を統括するコントローラクラス。
    スラッシュコマンド実行と TUI メニュー/ショートカット操作の双方から共通利用されます。
    """

    def __init__(
        self,
        config: AppConfig,
        *,
        interaction_handler: InteractionHandler | None = None,
        approval_callback: Callable[[str], str | bool] | None = None,
        ask_user_callback: Callable[[str, list[str] | None, str], str] | None = None,
        iteration_limit_callback: Callable[[], tuple[bool, int]] | None = None,
        secret_request_callback: Callable[[str, str], str | None] | None = None,
        quota_confirm_callback: Callable[[str, str, int, int], tuple[bool, int | None]]
        | None = None,
        api_key: str | None = None,
        user_home_dir: str | Path | None = None,
        client_factory: Callable[..., LLMClient] | None = None,
        mcp_session_factory: Callable[..., McpSessionClient] | None = None,
    ) -> None:
        self.config: AppConfig = config
        self.project_path = config.project_path
        self.current_model: str = config.resolved_initial_model
        self.sampling: SamplingConfig = self.config.resolve_sampling_for_model(
            self.current_model
        )
        self.thinking_level: str = normalize_thinking_level(
            config.thinking_level,
            provider=config.provider,
        )
        self._user_home_dir: Path | None = (
            Path(user_home_dir).resolve() if user_home_dir is not None else None
        )
        self._client_factory: Callable[..., LLMClient] | None = client_factory
        self._mcp_session_factory: Callable[..., McpSessionClient] | None = (
            mcp_session_factory
        )
        self.mcp_manager: McpManager | None = None

        self._interaction_handler: InteractionHandler | None = interaction_handler
        self._approval_callback = approval_callback
        self._ask_user_callback = ask_user_callback
        self._iteration_limit_callback = iteration_limit_callback
        self._secret_request_callback = secret_request_callback
        self._quota_confirm_callback = quota_confirm_callback

        self.startup_warnings: list[str] = []
        self._trust_consent_resolved: bool = not config.requested_trust

        self._exec_lock = threading.Lock()
        self._active_cancel_event: threading.Event | None = None

        self._staged_attachments: list[StagedAttachment] = []
        self._staged_attachment_seq: int = 0
        self._turn_attachments: dict[str, list[StagedAttachment]] = {}

        self.circuit_breaker = CircuitBreaker()
        self.secret_store = SecretStore()
        self.quota_manager = ToolQuotaManager()
        trust_store_path = (
            self._user_home_dir / ".gemio" / "trusted_project_tools.json"
            if self._user_home_dir is not None
            else None
        )
        self.trusted_tools_store = TrustedProjectToolsStore(store_path=trust_store_path)
        self._pending_project_tools: list[tuple[ProjectToolCandidate, TrustStatus]] = []
        self._skipped_project_tools: list[tuple[ProjectToolCandidate, TrustStatus]] = []

        # --trust 指定時は UI 上でユーザーの同意を得るまで安全側モードで初期化する
        safe_initial_mode = (
            APPROVAL_MODE_EDIT if config.requested_edit else APPROVAL_MODE_NORMAL
        )
        self.project: Project = self._create_project(safe_initial_mode)

        self.tool_guard = ToolExecutionGuard(
            circuit_breaker=self.circuit_breaker,
            quota_manager=self.quota_manager,
            approval_mode_provider=lambda: self.project.approval_mode,
            approval_callback=self.on_approval,
            secret_resolver=self.secret_store.get,
            secret_requester=self.on_request_secret,
            quota_confirm_callback=self.on_confirm_tool_quota,
            on_kill_requested=self._on_guard_kill_requested,
        )

        self.token_tracker = TokenUsageTracker()
        self.chat_session = ChatSession()
        self._setup_tools_skills_and_prompts()

        self.ai_client: LLMClient
        self.chat_agent: ChatAgent
        self._init_ai_agents(api_key=api_key)

    # =====================================================================
    # 1. 初期化・対話ハンドラバインド・初期同意設定
    # =====================================================================

    def _create_project(self, initial_approval_mode: str) -> Project:
        if self.config.dev_mode:
            return DeveloperProject(
                self.project_path,
                require_approval=(initial_approval_mode == APPROVAL_MODE_NORMAL),
                approval_callback=self.on_approval,
                ask_user_callback=self.on_ask_user,
                container_name=self.config.container_name,
                approval_mode=initial_approval_mode,
                circuit_breaker=self.circuit_breaker,
            )
        return Project(
            self.project_path,
            require_approval=(initial_approval_mode == APPROVAL_MODE_NORMAL),
            approval_callback=self.on_approval,
            ask_user_callback=self.on_ask_user,
            approval_mode=initial_approval_mode,
            circuit_breaker=self.circuit_breaker,
        )

    def _register_toolset_and_collect_secrets(self, ts: Toolset) -> None:
        self.tool_registry.register_toolset(ts)
        if ts.required_secrets:
            self.secret_store.load_from_env(ts.required_secrets)

    def _setup_tools_skills_and_prompts(self) -> None:
        self.tool_registry = ToolRegistry()
        for ts in self.project.agent_toolsets():
            self._register_toolset_and_collect_secrets(ts)
        self._register_toolset_and_collect_secrets(get_builtin_toolset())

        # ユーザー共通拡張ツール (~/.gemio/tools/*.py)
        for user_ts in load_user_toolsets(
            home_dir=self._user_home_dir,
            on_warning=self.startup_warnings.append,
        ):
            self._register_toolset_and_collect_secrets(user_ts)

        # プロジェクト固有拡張ツール (<project>/.gemio/tools/*.py): 未実行スキャン + TOFU 照合
        candidates = scan_project_tool_candidates(
            self.project_path,
            on_warning=self.startup_warnings.append,
        )
        for cand in candidates:
            status = self.trusted_tools_store.check_status(self.project_path, cand)
            if status == "trusted":
                for proj_ts in load_tool_candidate(
                    cand,
                    trust_origin="project_local",
                    on_warning=self.startup_warnings.append,
                ):
                    self._register_toolset_and_collect_secrets(proj_ts)
            else:
                self._pending_project_tools.append((cand, status))

        # MCP サーバー群の初期化（起動時自動接続、失敗時は非致命警告）
        self._setup_mcp_tools()

        if self.config.dynamic_tools:
            self.tool_provider: ToolProvider = DynamicToolsetProvider(
                registry=self.tool_registry,
                guard=self.tool_guard,
            )
        else:
            self.tool_provider = StaticToolProvider(
                registry=self.tool_registry,
                guard=self.tool_guard,
            )

        user_skills_dir = (
            self._user_home_dir / ".gemio" / "skills"
            if self._user_home_dir is not None
            else None
        )
        loaded_skills = SkillLoader.load_all(
            project_root=self.project_path,
            user_skills_dir=user_skills_dir,
            on_warning=self.startup_warnings.append,
        )

        def _on_skill_activated(spec: SkillSpec) -> None:
            if (
                isinstance(self.tool_provider, DynamicToolsetProvider)
                and spec.recommended_toolsets
            ):
                self.tool_provider.activate_toolsets(spec.recommended_toolsets)

        self.skill_manager = SkillManager(
            skills=loaded_skills,
            on_skill_activated=_on_skill_activated,
        )
        self.tool_provider.register_extra_tools(self.skill_manager.get_meta_tools())

        self.prompt_composer = SystemPromptComposer(
            tool_provider=self.tool_provider,
            skill_manager=self.skill_manager,
            extra_sections=[
                self.project.get_system_instruction(),
            ],
        )

    def _setup_mcp_tools(self) -> None:
        """
        設定済み MCP サーバー群の起動時初期化を行います。

        - `mcp_enabled=False` または `mcp_servers` が空の場合は何もしません。
        - 全サーバーの `required_secrets` をホスト環境から先行取り込みした上で
          `McpManager.connect_all()` を実行し、生成された全 `Toolset` を登録します。
        - 接続失敗・未設定シークレットのサーバーは起動を妨げず、
          物理パス秘匿済みの警告文を `startup_warnings` へ記録します。
        """
        if not (self.config.mcp_enabled and self.config.mcp_servers):
            return

        secret_keys: list[str] = []
        for server_cfg in self.config.mcp_servers:
            for raw_key in server_cfg.required_secrets:
                key = (raw_key or "").strip()
                if key and key not in secret_keys:
                    secret_keys.append(key)
        if secret_keys:
            self.secret_store.load_from_env(secret_keys)

        self.mcp_manager = McpManager(
            self.config.mcp_servers,
            secret_resolver=self.secret_store.get,
            session_factory=self._mcp_session_factory,
        )
        statuses, toolsets = self.mcp_manager.connect_all()
        for ts in toolsets:
            self.tool_registry.register_toolset(ts)

        for status in statuses:
            if not status.configured_enabled:
                continue
            if status.state == "disconnected":
                detail = redact_mcp_error_text(status.error_message)
                self.startup_warnings.append(
                    f"[警告] MCP サーバー '{status.server_name}' は未接続です: {detail}"
                )
            elif status.state == "failed":
                detail = redact_mcp_error_text(status.error_message)
                self.startup_warnings.append(
                    f"[警告] MCP サーバー '{status.server_name}' への接続に失敗しました: "
                    f"{detail}"
                )

        if self.config.dev_mode and any(
            status.configured_enabled for status in statuses
        ):
            self.startup_warnings.append(
                "開発者モード（--dev）で起動していますが、MCP サーバーはコンテナ外の"
                "ホスト側プロセスとして実行されます（無効化する場合は --no-mcp を"
                "指定してください）。"
            )

    def _find_mcp_status_for_toolset(
        self, toolset_name: str
    ) -> McpServerStatus | None:
        """ツールセット名（`mcp:<server>`）に対応する MCP 接続状態を返します。"""
        if self.mcp_manager is None:
            return None
        for status in self.mcp_manager.list_statuses():
            if status.toolset_name == toolset_name:
                return status
        return None

    def list_mcp_servers(self) -> list[dict[str, Any]]:
        """
        MCP サーバーの接続状態一覧を辞書リストとして返します。

        `mcp_manager` 未初期化時は空リストを返します。`error_message` は
        物理パス秘匿済みの安全な文字列のみを含みます。
        """
        if self.mcp_manager is None:
            return []
        items: list[dict[str, Any]] = []
        for status in self.mcp_manager.list_statuses():
            error_message = (
                redact_mcp_error_text(status.error_message)
                if status.error_message
                else ""
            )
            items.append(
                {
                    "server_name": status.server_name,
                    "toolset_name": status.toolset_name,
                    "configured_enabled": status.configured_enabled,
                    "state": status.state,
                    "tool_count": status.tool_count,
                    "error_message": error_message,
                    "missing_secrets": list(status.missing_secrets),
                    "host_side_process": status.host_side_process,
                }
            )
        return items

    def reconnect_mcp_server(self, server_name: str) -> McpServerStatus:
        """
        指定された MCP サーバーを再接続し、ツールレジストリを更新して状態を返します。

        Raises:
            ValueError: `mcp_manager` が未初期化の場合。
            KeyError: 未知のサーバー名が指定された場合。
        """
        if self.mcp_manager is None:
            raise ValueError("MCP マネージャが初期化されていません。")
        status, toolset = self.mcp_manager.reconnect_server(server_name)
        self.tool_registry.register_toolset(toolset)
        return status

    def _init_ai_agents(self, api_key: str | None = None) -> None:
        prev_client = getattr(self, "ai_client", None)
        if prev_client is not None:
            try:
                prev_client.close()
            except Exception:
                pass

        if self._client_factory is not None:
            self.ai_client = self._client_factory(
                model_name=self.current_model,
                api_key=api_key,
                token_tracker=self.token_tracker,
            )
        elif self.config.provider == "openai":
            self.ai_client = OpenAICompatClient(
                model_name=self.current_model,
                api_key=api_key,
                base_url=self.config.base_url,
                key_name=self.config.key_name,
                token_tracker=self.token_tracker,
            )
        else:
            self.ai_client = GenAIClient(
                model_name=self.current_model,
                api_key=api_key,
                key_name=self.config.key_name,
                token_tracker=self.token_tracker,
            )
        self.current_model = self.ai_client.model_name
        self.sampling = self.config.resolve_sampling_for_model(self.current_model)
        self._warn_on_plaintext_http_with_real_key(api_key=api_key)
        self.chat_agent = ChatAgent(
            client=self.ai_client,
            session=self.chat_session,
            tool_provider=self.tool_provider,
            prompt_composer=self.prompt_composer,
            max_iterations=self.config.max_iterations,
            on_iteration_limit=self.on_iteration_limit,
            on_prompt_start=self.project.on_prompt_start,
            on_prompt_end=self.project.on_prompt_end,
            thinking_level=self.thinking_level,
            sampling=self.sampling,
        )
        self._validate_initial_thinking_level()

    def _validate_initial_thinking_level(self) -> None:
        """
        起動時の思考深度と選択モデルの整合性を検証します（ケース A）。

        Gemini プロバイダで `auto` 以外が指定されている場合のみ Thinking 対応を検査し、
        非対応モデルであれば起動エラーにはせず `auto` へリセットして警告を記録します。
        `auto` のときは不要な同期 API 通信（models.get 等）を行いません。
        """
        if self.config.provider != "gemini":
            return
        if self.thinking_level == DEFAULT_THINKING_LEVEL:
            return
        if self.ai_client.supports_thinking(self.current_model):
            return

        self.thinking_level = DEFAULT_THINKING_LEVEL
        self.chat_agent.set_thinking_level(DEFAULT_THINKING_LEVEL)
        self.startup_warnings.append(
            f"[警告] 現在のモデル '{self.current_model}' は Thinking 非対応のため、"
            f"思考深度を '{DEFAULT_THINKING_LEVEL}' にリセットしました。"
        )

    def _warn_on_plaintext_http_with_real_key(self, api_key: str | None = None) -> None:
        """
        非ループバック先への平文 HTTP 接続かつ実 API キー使用時に起動警告を追加します。

        社内閉域プロキシ等の正当な利用を妨げないようブロックはせず、注意喚起のみを行います。
        警告メッセージには API キーの値（およびキー由来の情報）を含めません。
        """
        if self.config.provider != "openai":
            return

        base_url = self.config.base_url
        if not isinstance(base_url, str) or not base_url.strip():
            return
        if not base_url.strip().lower().startswith("http://"):
            return
        if is_loopback_base_url(base_url):
            return

        explicit_key = bool(isinstance(api_key, str) and api_key.strip())
        key_name_specified = bool(self.config.key_name)
        env_key_present = bool(os.environ.get("OPENAI_API_KEY", "").strip())
        if not (explicit_key or key_name_specified or env_key_present):
            return

        warning = (
            "[警告] 非ループバック先へ平文 HTTP (http://) で接続します: "
            f"{base_url.strip()}\n"
            "API キーが暗号化されずにネットワーク上を流れます。"
            "信頼できる閉域網内であることを確認するか、https:// の利用を検討してください。"
        )
        if warning not in self.startup_warnings:
            self.startup_warnings.append(warning)

    def bind_interaction_handler(self, handler: InteractionHandler | None) -> None:
        """TUI ブリッジ等の対話確認ハンドラを動的にバインドします。"""
        self._interaction_handler = handler

    @property
    def needs_initial_trust_consent(self) -> bool:
        """起動オプション --trust に対する初期同意確認が未解決かどうかを返します。"""
        return not self._trust_consent_resolved

    def apply_initial_trust_consent(self, consented: bool) -> tuple[str, bool]:
        """
        起動時のトラストモード同意確認結果を反映し、`(確定承認モード, fallback_from_trust)` を返します。
        """
        mode, fallback = self.config.resolve_initial_approval_mode(
            trust_consented=consented
        )
        self.project.set_approval_mode(mode)
        self._trust_consent_resolved = True
        return mode, fallback

    # =====================================================================
    # 2. Project / ToolExecutionGuard / ChatAgent からの同期コールバック中継
    # =====================================================================

    def _on_guard_kill_requested(self) -> None:
        """拡張ツール承認で 'k' (Kill) が選択された際のプロセス強制終了中継。"""
        self.project.terminate_active_process()
        self.close()

    def on_approval(self, action_description: str) -> str | bool:
        """破壊的操作・外部通信ツール実行前の Human-in-the-loop 承認確認コールバック。"""
        if self._interaction_handler is not None:
            return self._interaction_handler.request_approval(action_description)
        if self._approval_callback is not None:
            return self._approval_callback(action_description)
        return "n"

    def on_ask_user(
        self,
        question: str,
        options: list[str] | None = None,
        context: str = "",
    ) -> str:
        """ask_user ツールによるユーザー確認・質問コールバック。"""
        if self._interaction_handler is not None:
            return self._interaction_handler.ask_user(question, options, context)
        if self._ask_user_callback is not None:
            return self._ask_user_callback(question, options, context)
        return ""

    def on_iteration_limit(self) -> tuple[bool, int]:
        """連続ツール呼び出し上限到達時の継続確認コールバック。"""
        if self._interaction_handler is not None:
            return self._interaction_handler.confirm_iteration_limit()
        if self._iteration_limit_callback is not None:
            return self._iteration_limit_callback()
        return False, 0

    def on_request_secret(self, secret_name: str, toolset_name: str) -> str | None:
        """拡張ツールが要求する未設定シークレットのオンデマンド入力コールバック。"""
        entered: str | None = None
        if self._interaction_handler is not None:
            entered = self._interaction_handler.request_secret(
                secret_name, toolset_name
            )
        elif self._secret_request_callback is not None:
            entered = self._secret_request_callback(secret_name, toolset_name)

        if entered and entered.strip():
            self.secret_store.set(secret_name, entered)
            return entered.strip()
        return None

    def on_confirm_tool_quota(
        self,
        tool_name: str,
        scope: str,
        current_count: int,
        limit: int,
    ) -> tuple[bool, int | None]:
        """ツール呼び出し回数上限到達時の追加許可確認コールバック。"""
        if self._interaction_handler is not None:
            return self._interaction_handler.confirm_tool_quota(
                tool_name, scope, current_count, limit
            )
        if self._quota_confirm_callback is not None:
            return self._quota_confirm_callback(
                tool_name, scope, current_count, limit
            )
        return False, 0

    # =====================================================================
    # 3. 拡張ツール信頼検証（TOFU）・設定・シークレット・クォータ管理API
    # =====================================================================

    @property
    def has_pending_project_tools(self) -> bool:
        """未確認のプロジェクトローカル拡張ツール（.gemio/tools/*.py）が残っているかを返します。"""
        return bool(self._pending_project_tools)

    def get_pending_project_tools(self) -> list[tuple[ProjectToolCandidate, TrustStatus]]:
        """未確認のプロジェクトローカル拡張ツール候補と状態一覧（コピー）を返します。"""
        return list(self._pending_project_tools)

    def get_skipped_project_tools(self) -> list[tuple[ProjectToolCandidate, TrustStatus]]:
        """ユーザーが起動時に読み込みを見送ったプロジェクトローカル拡張ツール候補一覧を返します。"""
        return list(self._skipped_project_tools)

    def resolve_pending_project_tool(
        self,
        module_name: str,
        *,
        trust_and_load: bool,
    ) -> list[Toolset]:
        """
        保留中のプロジェクトローカル拡張ツール1件について承認/拒否を確定します。
        `trust_and_load=True` の場合は TOFU 記録を保存してロード・登録し、
        `False` の場合はロードせずスキップ済みリストへ移動します。
        """
        target_idx = next(
            (
                i
                for i, (cand, _) in enumerate(self._pending_project_tools)
                if cand.module_name == module_name
            ),
            None,
        )
        if target_idx is None:
            return []

        cand, status = self._pending_project_tools.pop(target_idx)
        if not trust_and_load:
            self._skipped_project_tools.append((cand, status))
            return []

        self.trusted_tools_store.mark_trusted(self.project_path, cand)
        loaded = load_tool_candidate(
            cand,
            trust_origin="project_local",
            on_warning=self.startup_warnings.append,
        )
        for ts in loaded:
            self._register_toolset_and_collect_secrets(ts)
        return loaded

    def load_skipped_project_tool(
        self,
        module_name: str,
        *,
        trust_and_load: bool = True,
    ) -> list[Toolset]:
        """
        起動時にスキップしたプロジェクトローカル拡張ツールを後から承認・ロードします。
        """
        target_idx = next(
            (
                i
                for i, (cand, _) in enumerate(self._skipped_project_tools)
                if cand.module_name == module_name
            ),
            None,
        )
        if target_idx is None:
            return []

        cand, _ = self._skipped_project_tools[target_idx]
        if not trust_and_load:
            return []

        self._skipped_project_tools.pop(target_idx)
        self.trusted_tools_store.mark_trusted(self.project_path, cand)
        loaded = load_tool_candidate(
            cand,
            trust_origin="project_local",
            on_warning=self.startup_warnings.append,
        )
        for ts in loaded:
            self._register_toolset_and_collect_secrets(ts)
        return loaded

    def list_toolsets_status(self) -> list[dict[str, Any]]:
        """
        登録されている全 Toolset の設定・シークレット状況・クォータ統計の構造化一覧を返します。
        """
        items: list[dict[str, Any]] = []
        for ts in self.tool_registry.list_toolsets():
            missing_secrets = [
                k for k in ts.required_secrets if not self.secret_store.has(k)
            ]
            tools_info: list[dict[str, Any]] = []
            for spec in ts.tools:
                policy = ts.get_effective_policy(spec)
                turn_lim, sess_lim = self.quota_manager.get_effective_limits(
                    spec.name, ts.name, policy
                )
                turn_cnt, sess_cnt = self.quota_manager.get_counts(spec.name)
                tools_info.append(
                    {
                        "name": spec.name,
                        "summary": spec.summary,
                        "approval": policy.approval.value,
                        "turn_count": turn_cnt,
                        "turn_limit": turn_lim,
                        "session_count": sess_cnt,
                        "session_limit": sess_lim,
                        "default_turn_limit": policy.default_max_calls_per_turn,
                        "default_session_limit": policy.default_max_calls_per_session,
                    }
                )

            if tools_info:
                primary_approval = tools_info[0]["approval"]
            elif ts.default_policy is not None:
                primary_approval = ts.default_policy.approval.value
            else:
                primary_approval = "read_only"

            item: dict[str, Any] = {
                "name": ts.name,
                "description": ts.description,
                "enabled": ts.enabled,
                "always_active": ts.always_active,
                "self_managed_guard": ts.self_managed_guard,
                "trust_origin": ts.trust_origin,
                "primary_approval": primary_approval,
                "required_secrets": list(ts.required_secrets),
                "missing_secrets": missing_secrets,
                "tools": tools_info,
                "is_mcp": False,
            }
            if ts.trust_origin == "mcp":
                mcp_status = self._find_mcp_status_for_toolset(ts.name)
                if mcp_status is not None:
                    server_name = mcp_status.server_name
                    mcp_state = mcp_status.state
                    mcp_error = (
                        redact_mcp_error_text(mcp_status.error_message)
                        if mcp_status.error_message
                        else ""
                    )
                else:
                    server_name = (
                        ts.name.split(":", 1)[1]
                        if ts.name.startswith("mcp:") and ":" in ts.name
                        else ts.name
                    )
                    mcp_state = "connected" if ts.enabled else "disconnected"
                    mcp_error = ""
                item.update(
                    {
                        "is_mcp": True,
                        "mcp_server_name": server_name,
                        "mcp_state": mcp_state,
                        "mcp_error": mcp_error,
                        "host_side_process": True,
                        "dev_mode": self.config.dev_mode,
                    }
                )
            items.append(item)
        return items

    def set_toolset_enabled(self, toolset_name: str, enabled: bool) -> bool:
        """
        指定されたツールセットの有効・無効（enabled）を切り替えます。

        MCP ツールセットを `enabled=True` へ変更する場合は、現在の接続状態が
        `connected` であるときのみ許可します（未接続サーバーの接続操作は
        `reconnect_mcp_server()` に一本化し、状態を変更せず `False` を返します）。
        見つからない場合は `False` を返します。
        """
        ts = self.tool_registry.get_toolset(toolset_name.strip())
        if ts is None:
            return False
        if ts.trust_origin == "mcp" and enabled:
            mcp_status = self._find_mcp_status_for_toolset(ts.name)
            current_state = (
                mcp_status.state
                if mcp_status is not None
                else ("connected" if ts.enabled else "disconnected")
            )
            if current_state != "connected":
                return False
        ts.enabled = bool(enabled)
        return True

    def set_tool_secret(self, key_name: str, value: str) -> None:
        """拡張ツール用シークレットをメモリ内ストアへ登録・更新します。"""
        self.secret_store.set(key_name, value)

    def clear_tool_secret(self, key_name: str) -> bool:
        """拡張ツール用シークレットをメモリ内ストアから削除します。"""
        return self.secret_store.remove(key_name)

    def set_tool_quota_override(
        self,
        target_name: str,
        *,
        max_per_turn: int | None | object = _UNSET,
        max_per_session: int | None | object = _UNSET,
    ) -> None:
        """ツールまたはツールセット単位で呼び出し回数上限を上書き設定します。"""
        kwargs: dict[str, Any] = {}
        if max_per_turn is not _UNSET:
            kwargs["max_per_turn"] = max_per_turn
        if max_per_session is not _UNSET:
            kwargs["max_per_session"] = max_per_session
        self.quota_manager.set_override(target_name, **kwargs)

    def clear_tool_quota_override(self, target_name: str) -> None:
        """指定ツール/ツールセットの上限上書きを解除し ToolPolicy 既定値へ戻します。"""
        self.quota_manager.clear_override(target_name)

    # =====================================================================
    # 4. 状態スナップショット・診断情報取得
    # =====================================================================

    def get_token_usage(self) -> dict[str, int]:
        """現在のコンテキスト量・累積トークン量・履歴メッセージ数を返します。"""
        return self.token_tracker.get_snapshot(
            history_messages=self.chat_session.history.message_count,
        )

    def get_snapshot(self) -> SessionSnapshot:
        """UI のステータスバーや診断表示向けの不変状態スナップショットを返します。"""
        is_dev = isinstance(self.project, DeveloperProject)
        container = self.project.container_name if is_dev else None
        usage = self.get_token_usage()

        return SessionSnapshot(
            project_name=self.project_path.name or str(self.project_path),
            project_path=self.project_path,
            is_dev_mode=is_dev,
            container_name=container,
            approval_mode=self.project.approval_mode,
            current_model=self.current_model,
            context_tokens=int(usage.get("last_prompt_tokens", 0)),
            cumulative_tokens=int(usage.get("cumulative_total_tokens", 0)),
            total_api_calls=int(usage.get("total_api_calls", 0)),
            turn_count=self.chat_session.history.turn_count,
            has_summary=bool(self.chat_session.history.summary_text),
            active_skills=tuple(self.skill_manager.active_skill_names),
            dynamic_tools_enabled=isinstance(
                self.tool_provider, DynamicToolsetProvider
            ),
            pending_project_tools_count=len(self._pending_project_tools),
            provider_name=self.config.provider,
            base_url=self.config.base_url,
            profile_name=self.config.profile_name,
            key_name=self.config.key_name,
            api_key_env=self.config.api_key_env,
            thinking_level=self.thinking_level,
            staged_attachment_count=len(self._staged_attachments),
            staged_attachment_bytes=self.staged_attachment_bytes,
        )

    def inspect_sandbox(self) -> dict[str, Any]:
        """
        ワークスペース保護・サンドボックス診断情報を辞書として返します。
        基本モードと開発者モードの双方で一貫して呼び出し可能です。
        """
        if isinstance(self.project, DeveloperProject):
            status = dict(self.project.inspect_sandbox_status())
            status["is_dev_mode"] = True
            status["project_path"] = self.project.path
            status["approval_mode"] = self.project.approval_mode
            return status

        return {
            "is_dev_mode": False,
            "project_path": self.project.path,
            "approval_mode": self.project.approval_mode,
            "entries": [],
            "warnings": [],
            "sensitive_env_keys": [],
        }

    # =====================================================================
    # 4.5 添付ファイル管理（ステージング・安全検証・ファイルピッカー補助）
    # =====================================================================

    @staticmethod
    def _split_raw_path_parts(raw_path: str) -> tuple[str, ...]:
        """入力パス文字列を OS 非依存の要素列へ分解します（機密判定の事前チェック用）。"""
        normalized = raw_path.replace("\\", "/")
        return tuple(part for part in normalized.split("/") if part not in ("", "."))

    def _resolve_attachment_candidate_path(self, raw_path: str | Path) -> Path:
        """
        添付・ピッカー対象パスを解決します。

        `~` 展開をサポートし、相対パスはプロジェクトルート基準、絶対パスはそのまま解決します
        （プロジェクト外ファイルも許可）。解決できない場合は ValueError を送出します。
        """
        raw_str = str(raw_path).strip() if raw_path is not None else ""
        if not raw_str:
            raise ValueError("添付するファイルのパスが指定されていません。")
        try:
            expanded = Path(raw_str).expanduser()
        except (RuntimeError, KeyError):
            raise ValueError("指定されたパスを解決できません。")
        if not expanded.is_absolute():
            expanded = self.project.project_path / expanded
        try:
            return expanded.resolve()
        except (OSError, RuntimeError):
            raise ValueError("指定されたパスを解決できません。")

    def _is_blocked_attachment_path(self, raw_path: str, resolved: Path | None) -> bool:
        """入力パスおよび実体解決後パスが機密ファイル・機密ディレクトリに該当するかを判定します。"""
        raw_str = raw_path.strip()
        if raw_str:
            raw_parts = self._split_raw_path_parts(raw_str)
            if raw_parts and (
                Project._is_secret_file(raw_parts[-1])
                or Project._is_secret_dir(raw_parts)
            ):
                return True
        if resolved is not None:
            if Project._is_secret_file(resolved.name):
                return True
            if Project._is_secret_dir(resolved.parts):
                return True
        return False

    def is_path_blocked_for_attachment(self, path: Path | str) -> bool:
        """
        指定パスが添付・ファイルピッカー表示の対象外（機密ファイル・機密ディレクトリ）かを判定します。

        ファイルピッカー（Phase 3 TUI 層）から安全な一覧・選択制御に利用できる UI 非依存ヘルパーです。
        """
        raw_str = str(path).strip() if path is not None else ""
        if not raw_str:
            return True
        try:
            expanded = Path(raw_str).expanduser()
        except (RuntimeError, KeyError):
            return True
        if not expanded.is_absolute():
            expanded = self.project.project_path / expanded
        try:
            resolved: Path | None = expanded.resolve()
        except (OSError, RuntimeError):
            resolved = None
        return self._is_blocked_attachment_path(raw_str, resolved)

    def stage_attachment_from_path(
        self,
        raw_path: str,
    ) -> tuple[StagedAttachment, list[str]]:
        """
        指定パスのファイルを安全に検証してステージング添付へ追加します。

        機密ファイル・機密ディレクトリ（プロジェクト内外共通）、存在しないパス・ディレクトリ、
        空ファイル・15MB 超ファイル、履歴＋ステージング合計 15MB 超過を拒否します。
        返却するエラー・警告メッセージにはローカル絶対パスを含めません。

        Returns:
            `(ステージング済み StagedAttachment, 警告メッセージ一覧)`
        """
        resolved = self._resolve_attachment_candidate_path(raw_path)
        display_name = resolved.name or "attachment"
        raw_str = str(raw_path)

        if self._is_blocked_attachment_path(raw_str, resolved):
            raise ValueError(
                "セキュリティ保護のため、機密ファイルまたは機密ディレクトリ内のファイルは"
                f"添付できません（対象: {display_name}）。"
            )
        if not resolved.exists():
            raise ValueError(f"指定されたファイルが存在しません: {display_name}")
        if not resolved.is_file():
            raise ValueError(
                f"指定されたパスは通常ファイルではありません: {display_name}"
            )

        try:
            file_size = resolved.stat().st_size
        except OSError:
            raise ValueError(f"ファイル情報を取得できません: {display_name}")
        if file_size == 0:
            raise ValueError(f"空のファイルは添付できません: {display_name}")
        if file_size > MAX_SINGLE_ATTACHMENT_BYTES:
            raise ValueError(
                "添付ファイルのサイズが上限を超えています"
                f"（ファイル: {display_name}, "
                f"サイズ: {format_byte_size(file_size)}, "
                f"上限: {format_byte_size(MAX_SINGLE_ATTACHMENT_BYTES)}）。"
            )

        try:
            with open(resolved, "rb") as f:
                data = f.read()
        except OSError:
            raise ValueError(f"ファイルを読み込めません: {display_name}")

        media = build_media_attachment(
            data,
            display_name=display_name,
            expected_extension=resolved.suffix,
        )

        existing_history_bytes = (
            self.chat_agent.session.history.total_attachment_bytes
        )
        staged_bytes = self.staged_attachment_bytes
        if (
            existing_history_bytes + staged_bytes + media.size_bytes
            > MAX_REQUEST_ATTACHMENTS_BYTES
        ):
            limit_label = format_byte_size(MAX_REQUEST_ATTACHMENTS_BYTES)
            raise AttachmentSizeLimitError(
                "添付ファイルの合計サイズが送信上限を超えています。"
                f"（履歴内の添付: {format_byte_size(existing_history_bytes)}, "
                f"ステージング済み: {format_byte_size(staged_bytes)}, "
                f"今回の添付: {format_byte_size(media.size_bytes)}, "
                f"上限: {limit_label}）\n"
                "「/compact」で過去の添付を要約整理するか、"
                "添付を解除してから再度お試しください。"
            )

        warnings: list[str] = []
        if media.is_animated:
            warnings.append(
                f"アニメーション GIF ({media.display_name}) を検出しました。"
                "モデルやプロバイダによっては先頭フレームのみ処理されるか、"
                "エラーになる場合があります。"
            )

        self._staged_attachment_seq += 1
        staged = StagedAttachment(
            attachment_id=f"att-{self._staged_attachment_seq}",
            media=media,
            local_path=resolved,
        )
        self._staged_attachments.append(staged)
        return staged, warnings

    def get_staged_attachments(self) -> list[StagedAttachment]:
        """現在ステージング済みの添付一覧（コピー）を返します。"""
        return list(self._staged_attachments)

    @property
    def staged_attachment_bytes(self) -> int:
        """現在ステージング済み添付の合計バイト数を返します。"""
        return sum(staged.media.size_bytes for staged in self._staged_attachments)

    def unstage_attachment(self, attachment_id: str) -> bool:
        """指定された attachment_id のステージング添付を解除します（存在しなければ False）。"""
        for idx, staged in enumerate(self._staged_attachments):
            if staged.attachment_id == attachment_id:
                del self._staged_attachments[idx]
                return True
        return False

    def clear_staged_attachments(self) -> int:
        """ステージング済み添付をすべて解除し、解除した件数を返します。"""
        count = len(self._staged_attachments)
        self._staged_attachments.clear()
        return count

    def get_turn_attachments(self, turn_id: str) -> list[StagedAttachment]:
        """
        過去ターンに紐づく添付一覧（外部プレビュー参照用コピー）を返します。

        App 層内に閉じ込める参照マップであり、Core 層へは渡しません。
        """
        return list(self._turn_attachments.get(turn_id, ()))

    def list_attachment_directory(
        self,
        directory: Path | str | None = None,
    ) -> AttachmentDirectoryListing:
        """
        ファイルピッカー向けに、指定ディレクトリ配下の安全な一覧を返します。

        サブディレクトリと対応拡張子ファイルのみを返し、機密ディレクトリ・機密ファイルは
        常に非表示にします。プロジェクト内では `Project.IGNORED_DIRS` 等も除外します。
        `directory=None` の場合はプロジェクトルートを対象とします。
        """
        if directory is None:
            resolved_dir = self.project.project_path
        else:
            resolved_dir = self._resolve_attachment_candidate_path(directory)

        display_dir_name = resolved_dir.name or "directory"
        if self.is_path_blocked_for_attachment(resolved_dir):
            raise ValueError(
                "セキュリティ保護のため、機密ディレクトリ内の一覧は表示できません"
                f"（対象: {display_dir_name}）。"
            )
        if not resolved_dir.exists():
            raise ValueError(
                f"指定されたディレクトリが存在しません: {display_dir_name}"
            )
        if not resolved_dir.is_dir():
            raise ValueError(
                f"指定されたパスはディレクトリではありません: {display_dir_name}"
            )

        inside_project = resolved_dir.is_relative_to(self.project.project_path)
        try:
            raw_entries = list(resolved_dir.iterdir())
        except OSError:
            raise ValueError(f"ディレクトリを読み込めません: {display_dir_name}")

        entries: list[AttachmentDirectoryEntry] = []
        for entry in raw_entries:
            name = entry.name
            try:
                is_dir = entry.is_dir()
            except OSError:
                continue

            if is_dir:
                if Project._is_secret_dir((name,)):
                    continue
                if inside_project and Project._is_ignored_dir_name(name):
                    continue
                if self.is_path_blocked_for_attachment(entry):
                    continue
                entries.append(
                    AttachmentDirectoryEntry(
                        name=name,
                        path=entry,
                        is_dir=True,
                    )
                )
                continue

            try:
                if not entry.is_file():
                    continue
            except OSError:
                continue
            if Project._is_secret_file(name) or Project._is_secret_dir((name,)):
                continue
            if self.is_path_blocked_for_attachment(entry):
                continue
            mime_type = SUPPORTED_MEDIA_EXTENSIONS.get(entry.suffix.lower())
            if mime_type is None:
                continue
            try:
                size_bytes: int | None = entry.stat().st_size
            except OSError:
                size_bytes = None
            entries.append(
                AttachmentDirectoryEntry(
                    name=name,
                    path=entry,
                    is_dir=False,
                    size_bytes=size_bytes,
                    mime_type=mime_type,
                )
            )

        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return AttachmentDirectoryListing(
            directory=resolved_dir,
            entries=tuple(entries),
        )

    def inspect_attachment_file_metadata(
        self,
        path: Path | str,
    ) -> AttachmentFileMetadata:
        """
        選択ファイルの軽量メタデータ（サイズ・種別・画像解像度等）を取得します。

        ファイル全体をメモリへ読み込まず、先頭ヘッダー領域のみを読み取って解析します。
        """
        resolved = self._resolve_attachment_candidate_path(path)
        display_name = resolved.name or "attachment"
        raw_str = str(path)
        if self._is_blocked_attachment_path(raw_str, resolved):
            raise ValueError(
                "セキュリティ保護のため、機密ファイルまたは機密ディレクトリ内のファイルは"
                f"参照できません（対象: {display_name}）。"
            )
        if not resolved.exists():
            raise ValueError(f"指定されたファイルが存在しません: {display_name}")
        if not resolved.is_file():
            raise ValueError(
                f"指定されたパスは通常ファイルではありません: {display_name}"
            )

        try:
            size_bytes = resolved.stat().st_size
        except OSError:
            raise ValueError(f"ファイル情報を取得できません: {display_name}")

        extension_mime = SUPPORTED_MEDIA_EXTENSIONS.get(resolved.suffix.lower())
        try:
            with open(resolved, "rb") as f:
                header = f.read(ATTACHMENT_METADATA_HEADER_BYTES)
        except OSError:
            raise ValueError(f"ファイルを読み込めません: {display_name}")

        detected_mime: str | None = None
        width: int | None = None
        height: int | None = None
        is_animated = False
        if header:
            detected_mime = detect_media_mime_type(header)
            if detected_mime is not None and detected_mime.startswith("image/"):
                dimensions = extract_image_dimensions(header, detected_mime)
                if dimensions is not None:
                    width, height = dimensions
            if detected_mime == "image/gif" and is_animated_gif(header):
                is_animated = True

        return AttachmentFileMetadata(
            name=display_name,
            size_bytes=size_bytes,
            extension_mime_type=extension_mime,
            detected_mime_type=detected_mime,
            width=width,
            height=height,
            is_animated=is_animated,
        )

    # =====================================================================
    # 5. 設定変更・セッション操作API
    # =====================================================================

    def set_approval_mode(self, mode: str) -> tuple[str, bool]:
        """
        承認モード ('normal' | 'edit' | 'trust') を設定し、`(現在モード, 変更されたか)` を返します。
        """
        prev = self.project.approval_mode
        self.project.set_approval_mode(mode)
        curr = self.project.approval_mode
        return curr, (prev != curr)

    def set_edit_mode(self, enable: bool | None = None) -> tuple[bool, bool]:
        """
        エディットモードを設定（enable=None 時はトグル）し、`(現在edit_modeか, 変更されたか)` を返します。
        """
        target = (not self.project.edit_mode) if enable is None else enable
        if target and not self.project.edit_mode:
            self.project.set_edit_mode(True)
            return True, True
        if not target and self.project.edit_mode:
            self.project.set_edit_mode(False)
            return False, True
        return self.project.edit_mode, False

    def set_trust_mode(self, enable: bool) -> tuple[bool, bool]:
        """
        トラストモードを設定し、`(現在trust_modeか, 変更されたか)` を返します。
        ※有効化前のユーザー同意確認は UI 層で行ってから enable=True を渡してください。
        """
        if enable and not self.project.trust_mode:
            self.project.set_trust_mode(True)
            return True, True
        if not enable and self.project.trust_mode:
            self.project.set_trust_mode(False)
            return False, True
        return self.project.trust_mode, False

    @property
    def has_cached_models(self) -> bool:
        """APIからモデル一覧を一度でも取得・キャッシュ済みかどうかを返します。"""
        return self.ai_client.get_cached_models() is not None

    def get_cached_models(self) -> list[ModelInfo]:
        """
        通信を行わず即座に利用可能なモデル一覧（キャッシュ未取得時はフォールバック一覧）を返します。
        """
        cached = self.ai_client.get_cached_models()
        if cached is not None:
            return cached
        if self.config.provider != "gemini":
            # 未キャッシュ時は通信せず、現在選択中モデル 1 件のフォールバックを即返却する
            return [
                ModelInfo(
                    model_id=self.current_model,
                    description="OpenAI 互換モデル",
                    is_dynamic=False,
                )
            ]
        return get_fallback_model_catalog()

    def fetch_available_models(self, *, force_refresh: bool = False) -> list[ModelInfo]:
        """
        API からテキスト生成対応モデルの一覧とスペックを取得し、キャッシュを更新して返します。
        """
        return self.ai_client.list_available_models(force_refresh=force_refresh)

    def get_current_model_info(self) -> ModelInfo | None:
        """現在のAIモデルに関するキャッシュ済みスペック情報があれば返します。"""
        return self.ai_client.get_cached_model_info(self.current_model)

    def set_thinking_level(self, raw_level: str) -> tuple[str, bool, str | None]:
        """
        思考の深度（Thinking Depth）を設定し、`(確定値, 変更されたか, 警告メッセージ)` を返します。

        Gemini プロバイダで現在のモデルが Thinking 非対応の場合（ケース B）は、
        設定値を `auto` のまま維持し、警告メッセージを返します。

        Args:
            raw_level: 設定する深度プリセット（前後空白・大文字小文字は正規化されます）。

        Returns:
            `(確定した thinking_level, 変更されたか, 警告メッセージまたは None)`

        Raises:
            ValueError: プリセット外・数値文字列・空文字、または Gemini での
                `none` / `max` 指定時。
        """
        normalized = normalize_thinking_level(
            raw_level,
            provider=self.config.provider,
        )

        if (
            self.config.provider == "gemini"
            and normalized != DEFAULT_THINKING_LEVEL
            and not self.ai_client.supports_thinking(self.current_model)
        ):
            prev = self.thinking_level
            self.thinking_level = DEFAULT_THINKING_LEVEL
            self.chat_agent.set_thinking_level(DEFAULT_THINKING_LEVEL)
            warning = (
                f"現在のモデル '{self.current_model}' は Thinking 非対応のため"
                f"思考深度を設定できません（{DEFAULT_THINKING_LEVEL} を維持します）。"
            )
            return DEFAULT_THINKING_LEVEL, prev != DEFAULT_THINKING_LEVEL, warning

        prev = self.thinking_level
        self.thinking_level = normalized
        self.chat_agent.set_thinking_level(normalized)
        return normalized, prev != normalized, None

    def set_model_and_sync_thinking(
        self,
        model_name_or_alias: str,
    ) -> tuple[str, bool]:
        """
        使用するAIモデルを切り替え、`(解決後のモデル名, 思考深度をautoへリセットしたか)` を返します。

        切替先モデルに対する実効サンプリング設定（`[profiles.<name>]` > `[models."<M>"]` >
        未指定）を再解決し、`ChatAgent` へ即座に同期します。

        Gemini プロバイダで `auto` 以外を設定中に Thinking 非対応モデルへ切り替えた場合は、
        思考深度を `auto` へ自動リセットします（ケース C）。
        """
        resolved = resolve_model_name(
            model_name_or_alias,
            provider=self.config.provider,
        )
        self.ai_client.set_model(resolved)
        self.current_model = self.ai_client.model_name
        self.sampling = self.config.resolve_sampling_for_model(self.current_model)
        self.chat_agent.set_sampling(self.sampling)

        if (
            self.config.provider == "gemini"
            and self.thinking_level != DEFAULT_THINKING_LEVEL
            and not self.ai_client.supports_thinking(self.current_model)
        ):
            self.thinking_level = DEFAULT_THINKING_LEVEL
            self.chat_agent.set_thinking_level(DEFAULT_THINKING_LEVEL)
            return self.current_model, True
        return self.current_model, False

    def set_model(self, model_name_or_alias: str) -> str:
        """使用するAIモデルを切り替え、解決後のモデル名を返します。"""
        new_model, _ = self.set_model_and_sync_thinking(model_name_or_alias)
        return new_model

    def clear_session(self) -> dict[str, int]:
        """
        対話履歴・トークン統計・有効スキル・動的ツール状態・拒否保留状態・
        セッションクォータカウンタを一括リセットします。

        現在のサンプリング設定（`self.sampling` / `self.chat_agent.sampling`）は維持します。
        """
        reset_summary = self.chat_session.reset(
            token_tracker=self.token_tracker,
        )
        self.skill_manager.clear_active()
        if isinstance(self.tool_provider, DynamicToolsetProvider):
            self.tool_provider.reset_active_tools()
        self.project.reset_rejection_state()
        self.circuit_breaker.reset()
        self.quota_manager.reset_session()
        self.clear_staged_attachments()
        self._turn_attachments.clear()
        return reset_summary

    def rewind_turns(self, steps: int = 1) -> list[ChatTurn]:
        """直近から指定ターン数だけ対話履歴を巻き戻し、取り消された ChatTurn リストを返します。"""
        self.project.reset_rejection_state()
        self.circuit_breaker.reset()
        removed_turns = self.chat_session.rewind(steps=steps)
        for turn in removed_turns:
            self._turn_attachments.pop(turn.turn_id, None)
        return removed_turns

    def _refresh_context_tokens_after_compaction(self) -> None:
        """
        コンテキスト圧縮後の履歴・システム指示のトークン数を再計測し、
        成功した場合のみ token_tracker の直近コンテキスト量（last_prompt_tokens）を更新します。
        失敗時は既存の値を維持します。
        """
        request_contents = self.chat_session.build_request_contents()
        system_instruction = self.prompt_composer.compose()
        measured_tokens = self.ai_client.count_tokens(
            request_contents,
            system_instruction=system_instruction,
        )
        if measured_tokens is not None:
            self.token_tracker.set_context_tokens(measured_tokens)

    def compact_context(
        self,
        keep_recent_turns: int = 2,
        on_retry_warning: Callable[[str], None] | None = None,
    ) -> CompactionResult:
        """古い対話ターン群を構造化要約へ圧縮し、成功時は直近コンテキスト量を再計測して更新します。"""
        before_turn_ids = {
            turn.turn_id for turn in self.chat_session.history.turns
        }
        result = self.chat_session.compact(
            client=self.ai_client,
            keep_recent_turns=keep_recent_turns,
            on_retry_warning=on_retry_warning,
        )
        if result.compacted:
            remaining_turn_ids = {
                turn.turn_id for turn in self.chat_session.history.turns
            }
            for removed_id in before_turn_ids - remaining_turn_ids:
                self._turn_attachments.pop(removed_id, None)
            self._refresh_context_tokens_after_compaction()
        return result

    def get_last_assistant_response(self) -> str:
        """直近ターンのAI回答テキストを返します（存在しない場合は空文字列）。"""
        return self.chat_session.history.get_last_response_text()

    def get_last_user_prompt(self) -> str:
        """直近ターンのユーザー入力プロンプト文字列を返します（存在しない場合は空文字列）。"""
        return self.chat_session.history.get_last_prompt_text()

    def check_local_file_for_preview(
        self,
        target_path: Path | str,
    ) -> tuple[bool, Path | None, str | None]:
        """
        ローカルファイルパスがプロジェクト境界内かつ機密保護対象外の実在ファイルであるかを検証します。

        Returns:
            (プレビュー可能か, 解決済みPathまたはNone, 不可時の理由メッセージまたはNone)
        """
        try:
            resolved = self.project._verify_and_get_path(target_path, is_write=False)
        except PermissionError as err:
            return False, None, str(err)
        except Exception as err:
            return False, None, f"パス解決エラー: {err}"

        if not resolved.exists():
            return False, resolved, "指定されたパスが存在しません。"
        if not resolved.is_file():
            return False, resolved, "ディレクトリはプレビュー対象外です。"
        return True, resolved, None

    def read_local_file_for_preview(
        self,
        target_path: Path | str,
        *,
        max_chars: int = 100_000,
        max_lines: int = 2_000,
    ) -> tuple[bool, str, bool]:
        """
        プロジェクト境界・機密保護検査を通した上で、プレビュー用にローカルファイルを安全に読み込みます。

        Returns:
            (成功フラグ, 本文またはエラーメッセージ, サイズ/行数上限で省略されたか)
        """
        ok, resolved, err = self.check_local_file_for_preview(target_path)
        if not ok or resolved is None:
            return False, err or "ファイルを読み込めません。", False

        try:
            with open(resolved, "rb") as f:
                sample = f.read(8192)
            if b"\x00" in sample:
                return False, "バイナリファイルのためプレビューできません。", False

            with open(resolved, "r", encoding="utf-8") as f:
                raw_text = f.read(max_chars + 1)
        except UnicodeDecodeError:
            return False, "UTF-8 テキストではないためプレビューできません。", False
        except Exception as err:
            return False, f"ファイル読み込みエラー: {err}", False

        truncated = False
        if len(raw_text) > max_chars:
            raw_text = raw_text[:max_chars]
            truncated = True

        lines = raw_text.splitlines()
        if len(lines) > max_lines:
            raw_text = "\n".join(lines[:max_lines])
            truncated = True

        return True, raw_text, truncated

    # =====================================================================
    # 6. AI対話実行および安全なターン中断制御
    # =====================================================================

    @property
    def is_busy(self) -> bool:
        """現在AI対話を実行中かどうかを返します。"""
        with self._exec_lock:
            return self._active_cancel_event is not None

    def _begin_execution(self) -> threading.Event:
        with self._exec_lock:
            if self._active_cancel_event is not None:
                raise RuntimeError("別のAI処理が現在実行中です。")
            cancel_event = threading.Event()
            self._active_cancel_event = cancel_event
            return cancel_event

    def _end_execution(self, cancel_event: threading.Event) -> None:
        with self._exec_lock:
            if self._active_cancel_event is cancel_event:
                self._active_cancel_event = None

    def cancel_active_execution(self) -> bool:
        """
        現在実行中のターン（対話ループ）および稼働中のサンドボックス子プロセスを中断します。
        アプリケーション自体は終了せず、安全に次の入力待ちへ復帰させます。

        Returns:
            実行中の処理に対してキャンセルシグナルを送出した場合は True、アイドル時は False。
        """
        with self._exec_lock:
            cancel_event = self._active_cancel_event
        if cancel_event is None:
            return False

        cancel_event.set()
        self.project.terminate_active_process()
        return True

    def run_chat_turn(
        self,
        prompt: str,
        on_log: Callable | None = None,
    ) -> ChatTurnResult:
        """
        通常のプロンプト入力に対するAI思考・ツール実行ループを1ターン実行します。

        ステージング済み添付がある場合は `MediaAttachment` のみを Core 層へ渡し
        （`local_path` は渡さない）、ターン結果に応じてステージングをクリア／維持します。
        """
        staged_snapshot = list(self._staged_attachments)
        turn_attachments = [staged.media for staged in staged_snapshot]

        cancel_event = self._begin_execution()
        try:
            result = self.chat_agent.process_prompt(
                prompt,
                attachments=turn_attachments,
                on_log_append=on_log,
                cancel_event=cancel_event,
            )
        except AttachmentSizeLimitError:
            # サイズ上限エラー時はステージング済み添付を維持（復元）する
            raise
        finally:
            self._end_execution(cancel_event)

        turn = result.turn
        should_commit = (not result.aborted) or (turn.tool_call_count > 0)
        if staged_snapshot and should_commit:
            self._turn_attachments[turn.turn_id] = list(staged_snapshot)
            sent_ids = {staged.attachment_id for staged in staged_snapshot}
            self._staged_attachments = [
                staged
                for staged in self._staged_attachments
                if staged.attachment_id not in sent_ids
            ]
        return result

    def close(self) -> None:
        """
        実行中の子プロセス・MCP セッションを停止・回収し、
        API クライアントのリソースを解放します。
        """
        self.cancel_active_execution()
        self.project.terminate_active_process()
        if self.mcp_manager is not None:
            try:
                self.mcp_manager.close()
            except Exception:
                pass
        if self.ai_client is not None:
            try:
                self.ai_client.close()
            except Exception:
                pass


__all__ = [
    "GemioController",
]
