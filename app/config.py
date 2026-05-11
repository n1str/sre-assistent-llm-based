from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "llama3.2"
    llm_max_tokens: int = 2048
    llm_temperature: float = 0.2

    loki_url: str = "http://localhost:3100"
    jaeger_url: str = "http://localhost:16686"
    prometheus_url: str = "http://localhost:9090"

    log_level: str = "INFO"

    # Авторизация
    auth_enabled: bool = False
    # AUTH_PASSWORD_HASH — PBKDF2-SHA256 хэш пароля, hex.
    # Генерация: python3 -c "import hashlib,os; s=os.urandom(16).hex(); \
    #   print('SALT:', s); print('HASH:', hashlib.pbkdf2_hmac('sha256',b'пароль',s.encode(),260000).hex())"
    auth_password_hash: str = ""
    auth_salt: str = ""
    auth_session_ttl: int = 3600
    auth_max_attempts: int = 5
    auth_lockout_seconds: int = 300

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"

settings = Settings()
