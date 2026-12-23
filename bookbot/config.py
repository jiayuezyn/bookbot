import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: str = ".env") -> None:
    """Tiny .env reader: KEY=VALUE lines, real env vars win."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass
class Config:
    telegram_token: str
    admin_telegram_ids: tuple[str, ...]
    store: str                 # sheets | memory
    sheet_id: str
    google_credentials: str
    llm_provider: str          # anthropic | openai_compat
    llm_model: str
    llm_base_url: str
    llm_api_key: str
    llm_effort: str
    llm_reasoning: str         # local models: reasoning_effort sent to the server ("" = don't send)

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv()
        e = os.environ.get
        provider = e("LLM_PROVIDER", "anthropic")
        return cls(
            telegram_token=e("TELEGRAM_BOT_TOKEN", ""),
            admin_telegram_ids=tuple(x.strip() for x in e("ADMIN_TELEGRAM_IDS", "").split(",") if x.strip()),
            store=e("STORE", "sheets"),
            sheet_id=e("SHEET_ID", ""),
            google_credentials=e("GOOGLE_CREDENTIALS_FILE", "service_account.json"),
            llm_provider=provider,
            llm_model=e("LLM_MODEL", "claude-opus-5-5" if provider == "anthropic" else "qwen3:8b"),
            llm_base_url=e("LLM_BASE_URL", "http://localhost:11434/v1"),
            llm_api_key=e("LLM_API_KEY", "local"),
            llm_effort=e("LLM_EFFORT", "low"),
            llm_reasoning=e("LLM_REASONING", "none"),
        )

    def make_store(self):
        if self.store == "memory":
            from .demo import demo_store
            return demo_store()
        from .store.sheets import SheetsStore
        if not self.sheet_id:
            raise SystemExit("SHEET_ID is not set. Run: python -m bookbot setup")
        return SheetsStore(self.sheet_id, self.google_credentials)

    def make_provider(self):
        from .agent.providers import AnthropicProvider, OpenAICompatProvider
        if self.llm_provider == "anthropic":
            return AnthropicProvider(self.llm_model, self.llm_effort)
        if self.llm_provider == "openai_compat":
            return OpenAICompatProvider(self.llm_model, self.llm_base_url, self.llm_api_key, self.llm_reasoning)
        raise SystemExit(f"Unknown LLM_PROVIDER '{self.llm_provider}'")
