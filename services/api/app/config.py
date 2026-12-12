import os
import sys
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# services/api/app/config.py -> project root is three levels up from app/
PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(PROJECT_ROOT / ".env"), extra="ignore")

    database_url: str = "sqlite:///./dev.db"
    founder_token: str = ""
    # mock = free simulated agents everywhere; live = real models for the providers in live_providers
    model_mode: str = "mock"
    live_providers: str = "anthropic,openai,claude-code"

    max_task_retries: int = 2  # extra attempts after the first failure
    max_rework_rounds: int = 2  # QA FAIL -> rework loops before escalating to the founder
    approval_ttl_hours: int = 72

    # Spend caps in USD. 0 means "no real spending allowed". The founder sets them (PUT /budget
    # overrides these defaults); a call that could cross a cap is refused before it is sent.
    budget_monthly_usd: float = 0.0
    budget_daily_usd: float = 0.0
    budget_per_request_usd: float = 0.0

    # Provider keys: read from .env only, never logged, never stored in the database.
    anthropic_api_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    openai_default_model: str = "gpt-6.2-sol"  # used when an OpenAI agent has no model set

    # Claude Code local runner (Developer agent). Uses the founder's Claude subscription login.
    claude_code_exe: str = "claude"
    claude_code_timeout_s: int = 900
    workspaces_dir: Path = PROJECT_ROOT / "workspaces"
    # n8n-mcp (github.com/czlonkowski/n8n-mcp) in documentation-only mode: node docs and validation, no
    # n8n API key, so it cannot reach any n8n instance. Given to the Developer only with the "n8n_docs"
    # permission. Space-separated command; on Windows the npm shim needs "cmd /c n8n-mcp".
    n8n_docs_mcp_command: str = "cmd /c n8n-mcp" if sys.platform == "win32" else "n8n-mcp"
    # How long Claude Code waits for that server to start (its MCP_TIMEOUT, ms). Its default is 30 s, but
    # n8n-mcp on sql.js (no native SQLite build on this PC) took ~94 s to start on 2026-12-12 (request #60).
    n8n_docs_mcp_timeout_ms: int = 180_000

    # Skill playbooks (app/skills.py): SKILL.md folders read from here and added to agent prompts.
    skills_enabled: bool = True
    # expanduser, not Path.home(): a process started with a bare environment has no home and must still start.
    skills_dir: Path = Path(os.path.expanduser("~")) / ".claude" / "skills"
    # Fine-grained GitHub token for the agents' git and gh calls (only the agent repositories, Contents and
    # Pull requests). Read from .env only, never logged, never given to Claude Code. Empty = the founder's
    # own git / gh login is used.
    github_token: SecretStr = SecretStr("")

    # Isolated test runner (Docker, no network) for code written by the Developer agent
    testrunner_enabled: bool = True
    testrunner_image: str = "aico-testrunner:1"
    testrunner_timeout_s: int = 180

    # Second brain: Obsidian vault (agents write only here) + local embeddings for semantic search
    brain_dir: Path = PROJECT_ROOT / "Company-Brain"
    embeddings_enabled: bool = True
    embed_model: str = "BAAI/bge-small-en-v1.5"  # runs on this PC; text never leaves it
    embed_dim: int = 384
    models_dir: Path = PROJECT_ROOT / ".cache" / "models"

    # Command Center: requests run in a background worker so the API answers at once (tests: off)
    background_runs: bool = True
    # How background runs are executed (Milestone 5):
    #   thread = inside the API process, one at a time (app/runner.py; the default until the founder
    #            applies migration 0006 and starts a worker)
    #   queue  = a durable job in PostgreSQL, run by `python -m app.worker_runtime` (survives restarts)
    run_mode: str = "thread"
    tressair_status_file: Path | None = None
    session_days: int = 7  # how long a dashboard sign-in lasts
    events_poll_s: float = 1.0  # live event stream checks the audit log this often
    # Merge watch (app/merge_review.py): with the pr.merged rule on, the scheduler fetches this checkout's
    # origin/<branch> at most every events_git_interval_s seconds (fetch only, no token for a public repo)
    events_repo_dir: Path = PROJECT_ROOT
    events_repo_branch: str = "main"
    events_git_interval_s: int = 300

    # Milestone 6.1: where infra\backup.ps1 writes the nightly backups (read by /ops and the watchdog)
    backup_dir: Path = PROJECT_ROOT / "backups"
    # Milestone 6.6: remote access, all off by default (docs/REMOTE_ACCESS.md).
    founder_totp_secret: SecretStr = SecretStr("")  # set = the dashboard sign-in also needs a 6-digit code
    session_signing_key: SecretStr = SecretStr("")  # independent key required for two-step sessions
    cookie_secure: bool = False   # true behind https (Tailscale Serve): the session cookie is never sent over http
    remote_access: bool = False   # true = reachable from other devices: refuses to sign in without two-step codes
    # Milestone 6.2: encrypted off-site copy. Both empty = off. The key never leaves .env.
    offsite_dir: Path | None = None
    offsite_key: SecretStr = SecretStr("")
    # Milestone 7.1: TRESSAIR store on Shopify, ONE app with read AND write scopes (app/shopify.py, founder rule
    # 2026-12-08: no read-only setups). All empty = not connected.
    # shopify_shop is the store's subdomain (the part before .myshopify.com); it and the keys stay in .env only.
    shopify_shop: str = ""
    shopify_client_id: str = ""             # Dev Dashboard app (client credentials grant, token lasts 24 h)
    shopify_client_secret: SecretStr = SecretStr("")
    shopify_access_token: SecretStr = SecretStr("")  # alternative: an older admin-created custom app token
    shopify_api_version: str = "2026-10"
    shopify_low_stock: int = 5              # a tracked variant at or below this many is "low stock"
    # Milestone 7.3: the TRESSAIR automations on n8n Cloud (app/n8n.py); the key has read and write scopes.
    # Both empty = not connected.
    n8n_base_url: str = ""                  # e.g. https://<name>.app.n8n.cloud (no path)
    n8n_api_key: SecretStr = SecretStr("")
    n8n_workflow_filter: str = "tressair"   # only workflows whose name contains this (case ignored)
    # Milestone 7.4: sent as X-AICO-Secret to allow-listed webhooks so n8n can check the call came from here
    n8n_webhook_secret: SecretStr = SecretStr("")
    # Milestone 7.5: changes to the TRESSAIR store through the founder's confirmed gates (app/store_changes.py).
    # ON by default (founder, 2026-12-08); sent with the same Shopify app as above. false = recorded and judged only.
    store_writes_enabled: bool = True
    store_proposal_token: SecretStr = SecretStr("")  # lets other AIs (ChatGPT, Codex, ...) submit proposals only
    store_auto_price_pct: float = 10.0     # a price change up to this % applies by itself (founder, 2026-12-08)
    store_auto_daily_price: int = 5        # at most this many automatic price changes a day
    store_auto_daily_stock: int = 20       # at most this many automatic stock changes a day
    store_auto_daily_content: int = 50     # at most this many automatic text / tag / image changes a day

    def live_provider_set(self) -> set[str]:
        return {p.strip() for p in self.live_providers.split(",") if p.strip()}


settings = Settings()
