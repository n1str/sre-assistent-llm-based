# Ассистент SRE

Streamlit-приложение для анализа инцидентов. Собирает телеметрию из Grafana Loki, Jaeger и Prometheus, формирует компактный контекст и передаёт его в локальную LLM через цикл ReAct: модель запрашивает дополнительные данные инструментами (LogQL, Jaeger API, PromQL) до тех пор, пока не сформирует ответ.

## Архитектура

```
┌─────────────────────────────────────────────┐
│           Streamlit Web UI :8501            │
└────────────────────┬────────────────────────┘
                     │
┌────────────────────▼────────────────────────┐
│     Context Builder + LLM Orchestrator      │
│  DialogueManager → ContextAssembler         │
│         ReAct loop + tool-calling           │
└──────┬──────────────────────────┬───────────┘
       │                          │
┌──────▼──────────┐    ┌──────────▼────────────┐
│  Data Ingestion │    │      LLM Client       │
│  Loki  (LogQL)  │    │  Ollama / OpenAI API  │
│  Jaeger (HTTP)  │    └───────────────────────┘
│  Prometheus     │
└─────────────────┘
```

## Стек

- **UI:** Streamlit
- **LLM:** Ollama — модели с поддержкой `/v1/chat/completions` (endpoint совместим с OpenAI API)
- **Источники данных:** Grafana Loki, Jaeger, Prometheus (все опциональны)

## Требования

- Python 3.12+
- [Ollama](https://ollama.com) с загруженной моделью

## Быстрый старт

### 1. Ollama

```bash
# Linux/macOS
curl -fsSL https://ollama.com/install.sh | sh

# Скачать модель
ollama pull llama3.2
```

На Windows — установщик с [ollama.com/download](https://ollama.com/download).

### 2. Зависимости

```bash
python -m venv .venv
source .venv/bin/activate 
pip install -r requirements.txt
```

### 3. Конфигурация

```bash
cp .env.example .env
```

Минимальный `.env`:

```env
LLM_BASE_URL=http://localhost:11434/v1
LLM_MODEL=llama3.2
```

Если Loki/Jaeger/Prometheus недоступны — приложение запустится в режиме «только LLM».

### 4. Запуск

```bash
streamlit run app/main.py
```

Открыть: **http://localhost:8501**

## Структура проекта

```
├── app/
│   ├── main.py               # Streamlit UI + auth
│   ├── config.py             # Настройки (pydantic-settings)
│   ├── connectors/
│   │   ├── loki.py           # Grafana Loki (LogQL)
│   │   ├── jaeger.py         # Jaeger (трейсы)
│   │   └── prometheus.py     # Prometheus (метрики)
│   ├── core/
│   │   ├── assembler.py      # Context Assembler
│   │   ├── templates.py      # Prompt templates
│   │   └── dialogue.py       # Dialogue Manager (ReAct)
│   └── llm/
│       └── client.py         # LLM клиент
├── demo-app/                 # Демо-приложение с инструментацией
├── load-tester/              # Locust нагрузочный тест
├── requirements.txt
└── .env.example
```

## Модели

Приложение работает с любой моделью, доступной через Ollama, при условии поддержки tool calling. Ниже — ориентиры по требованиям к памяти:

| Модель | Параметры | VRAM (4-bit квантование) |
|--------|-----------|--------------------------|
| `llama3.2` | 3B | ~3 ГБ |
| `qwen2.5:7b` | 7B | ~5 ГБ |
| `llama3.1:8b` | 8B | ~6 ГБ |
| `mistral:7b` | 7B | ~5 ГБ |

Модели, не поддерживающие function calling, работают только в режиме диалога без вызова инструментов.

```bash
ollama pull llama3.2
```