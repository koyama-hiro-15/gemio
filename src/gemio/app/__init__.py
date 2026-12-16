"""
Gemio アプリケーション制御層（gemio.app）公開ファサード。

UI フレームワーク（Textual 等）に依存しないセッション統括・コマンド解析・状態モデルを提供します。
"""

from gemio.app.callbacks import InteractionHandler
from gemio.app.commands import (
    ChatPromptInput,
    ClearCommand,
    CompactCommand,
    CopyCommand,
    EditModeCommand,
    ExitCommand,
    HelpCommand,
    MaterialsCommand,
    ModelCommand,
    ParsedInput,
    RedrawCommand,
    RewindCommand,
    SandboxCommand,
    ThinkingCommand,
    TokensCommand,
    ToolsCommand,
    TrustModeCommand,
    parse_slash_command,
)
from gemio.app.config import (
    APP_DEFAULT_MAX_ITERATIONS,
    AppConfig,
    AppStartupError,
    validate_project_dir,
)
from gemio.app.controller import GemioController
from gemio.app.profiles import (
    ALLOWED_MODEL_FIELDS,
    ALLOWED_PROFILE_FIELDS,
    ALLOWED_TOP_LEVEL_FIELDS,
    FORBIDDEN_SECRET_FIELDS,
    MAX_MODEL_ID_LENGTH,
    MAX_PROFILES_FILE_BYTES,
    PROFILES_FILENAME,
    PROFILE_NAME_PATTERN,
    ConnectionProfile,
    ProfileCatalog,
    ProfileConfigError,
    format_profiles_listing,
    get_default_profiles_path,
    load_profile_catalog,
)
from gemio.app.secrets import (
    SecretStore,
    TrustStatus,
    TrustedProjectToolsStore,
    get_default_trust_store_path,
)
from gemio.app.state import (
    ContextHealth,
    SessionSnapshot,
)

__all__ = [
    "ALLOWED_MODEL_FIELDS",
    "ALLOWED_PROFILE_FIELDS",
    "ALLOWED_TOP_LEVEL_FIELDS",
    "APP_DEFAULT_MAX_ITERATIONS",
    "AppConfig",
    "AppStartupError",
    "ChatPromptInput",
    "ClearCommand",
    "CompactCommand",
    "ConnectionProfile",
    "ContextHealth",
    "CopyCommand",
    "EditModeCommand",
    "ExitCommand",
    "FORBIDDEN_SECRET_FIELDS",
    "GemioController",
    "HelpCommand",
    "InteractionHandler",
    "MAX_MODEL_ID_LENGTH",
    "MAX_PROFILES_FILE_BYTES",
    "MaterialsCommand",
    "ModelCommand",
    "PROFILES_FILENAME",
    "PROFILE_NAME_PATTERN",
    "ParsedInput",
    "ProfileCatalog",
    "ProfileConfigError",
    "RedrawCommand",
    "RewindCommand",
    "SandboxCommand",
    "SecretStore",
    "SessionSnapshot",
    "ThinkingCommand",
    "TokensCommand",
    "ToolsCommand",
    "TrustModeCommand",
    "TrustStatus",
    "TrustedProjectToolsStore",
    "format_profiles_listing",
    "get_default_profiles_path",
    "get_default_trust_store_path",
    "load_profile_catalog",
    "parse_slash_command",
    "validate_project_dir",
]
