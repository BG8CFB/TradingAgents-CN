<div align="center">

# TradingAgents-CN

**Multi-Agent AI Stock Research Platform for Chinese, Hong Kong & US Markets**

Custom No-LangGraph Dual-Protocol Engine · Spec-Driven Workflows · Bull/Bear Debate · Point-in-Time Verification & Reflection Loop · MCP & Agent Skills

[简体中文](./README.md) | **English**

[![Release](https://img.shields.io/github/v/release/BG8CFB/TradingAgents-CN?color=success&label=Release)](https://github.com/BG8CFB/TradingAgents-CN/releases)
[![Stars](https://img.shields.io/github/stars/BG8CFB/TradingAgents-CN?style=flat&color=gold)](https://github.com/BG8CFB/TradingAgents-CN/stargazers)
[![Live Demo](https://img.shields.io/badge/Demo-Live%20Site-orange?logo=googlechrome&logoColor=white)](http://nas.aonas.cn:3000/dashboard)
[![Python](https://img.shields.io/badge/Python-3.10--3.13-3776AB?logo=python&logoColor=white)](./pyproject.toml)
[![Vue](https://img.shields.io/badge/Vue-3.4%20%2B%20TypeScript-4FC08D?logo=vuedotjs&logoColor=white)](./frontend/package.json)
[![Docker](https://img.shields.io/badge/Docker-Compose%20Ready-2496ED?logo=docker&logoColor=white)](./docker-compose.yml)
[![License](https://img.shields.io/badge/License-Mixed%20(Apache%202.0%20%2F%20Proprietary)-blue)](./LICENSE)

[Live Demo](#-live-demo) · [Key Features](#-key-features) · [Screenshots](#-screenshots) · [Architecture](#-agent-architecture--workflows) · [Quick Start](#-quick-start) · [Docs](#-documentation) · [Community](#-community--contributing)

</div>

> **Maintainer**: Actively developed and maintained by [BG8CFB](https://github.com/BG8CFB) (latest release `v1.4.0`, ongoing iterations on `main`).
>
> **Disclaimer**: This project is strictly for educational and research purposes. It does not provide licensed investment advice. AI outputs are uncertain and financial markets carry risk.

---

## 🌐 Live Demo

Try the interface directly in your browser without local setup:

- **Demo URL**: [http://nas.aonas.cn:3000/dashboard](http://nas.aonas.cn:3000/dashboard)

> **Notes**:
> - Hosted on a self-run demo instance over HTTP; occasional latency or restarts may occur.
> - Do **not** enter personal secrets, private API keys, or real portfolio data on the public demo site.
> - Demo permissions or concurrency limits may apply. For full analysis and custom LLM/data-source configuration, please self-host with [Docker Compose](#-quick-start).

---

## ✨ Key Features

Rather than stopping at one-shot LLM summaries, TradingAgents-CN builds a **controllable, verifiable, and extensible** research workflow:

1. **Zero LangGraph / LangChain — Custom Dual-Protocol LLM Runtime (`app/llm/`)**
   - Talks directly to official **Anthropic Messages** and **OpenAI-compatible** SDKs with no black-box orchestration framework.
   - Supports reasoning/thinking blocks across protocols, layered context compaction, exponential-backoff retries, and hard caps on tool results.
   - **Real-time Events & Live Steering**: Agent events stream over WebSocket/SSE and persist for replay; users can inject steering messages into running agents between turns.
2. **Spec-Driven Workflow Engine (`app/engine/orchestrator/workflow/`)**
   - Clean `Spec → Compile → Execute` pipeline backed by MongoDB collections (`agent_specs` / `workflow_specs`). **Add/edit analysts, prompts, and workflows from the Web UI without touching Python.**
   - Toggle individual analysts, enable/disable workflow stages, and tune debate rounds on the fly before launching single or batch analysis.
   - **First-class Investment Horizon**: Short (`7` trading days), Mid (`20`), and Long (`60`) propagate end-to-end from launch config and prompt anchors to settlement windows and scorecards.
3. **Closed-Loop Research: Screening → Analysis → Verification → Reflection → Knowledge**
   - **Screening**: Built-in strategy templates, daily recommendations, and a nested `AND / OR / NOT` condition builder.
   - **Point-in-Time Verification**: Run historical `as_of` analyses with anti-lookahead data boundaries, settle outcomes against actual market moves, review manually, and track hit rates plus **Brier / ECE calibration**.
   - **Settlement & Knowledge Base**: Turn post-mortems into reviewed experience entries injected back into future runs, complete with **before/after effect comparison**.
4. **Unified Multi-Market Data Layer (`app/data/`)**
   - Supports **China A-Shares (CN)**, **Hong Kong (HK)**, and **US** equities behind a single `DataInterface` facade.
   - Built-in fallback router, circuit breaker, rate limiter, scheduled incremental sync, data-quality scoring, and sampling checks.
5. **MCP & Agent Skills Ecosystem**
   - Native MCP **consumer** built on the official `mcp` SDK to integrate external MCP servers.
   - Progressive-disclosure **Agent Skills** aligned with the [Agent Skills](https://agentskills.io/specification) spec (prompt-only, scripted, or with managed dependencies).
6. **Modern Full-Stack UI**
   - **Dark & Light themes** with responsive desktop/mobile layouts.
   - Authentication, RBAC, dynamic settings center, token usage tracking, audit logs, and **Markdown / Word / PDF** report exports.

---

## 📸 Screenshots

> Note: The UI is primarily in Simplified Chinese.

### Dashboard (Dark & Light Themes)

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/dashboard-dark.png" alt="Dashboard Dark Theme" />
      <p align="center"><em>Dark theme dashboard: quick analysis launch, recent runs, sync status</em></p>
    </td>
    <td width="50%">
      <img src="docs/images/dashboard-light.png" alt="Dashboard Light Theme" />
      <p align="center"><em>Light theme dashboard with one-click theme toggle</em></p>
    </td>
  </tr>
</table>

### Analysis Configuration & Stage Controls

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/analysis-config-dark.png" alt="Analysis Config" />
      <p align="center"><em>Market, 7/20/60-day horizon, workflow, analysts, and per-role LLM picker</em></p>
    </td>
    <td width="50%">
      <img src="docs/images/analysis-stages-dark.png" alt="Stage Toggles" />
      <p align="center"><em>Enable/disable pipeline stages and configure debate rounds</em></p>
    </td>
  </tr>
</table>

### Structured Reports & Data Center

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/task-report-dark.png" alt="Analysis Report" />
      <p align="center"><em>Structured report: stance, confidence, risk score, key price levels, execution plan</em></p>
    </td>
    <td width="50%">
      <img src="docs/images/data-center-dark.png" alt="Data Center" />
      <p align="center"><em>Data center: domain health, record counts, and sampling validation</em></p>
    </td>
  </tr>
</table>

### Custom Screening & Verification Analytics

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/screening-builder.png" alt="Screening Builder" />
      <p align="center"><em>Visual screening builder with nested logic and freshness indicators</em></p>
    </td>
    <td width="50%">
      <img src="docs/images/verification-stats.png" alt="Verification Stats" />
      <p align="center"><em>Verification dashboard: hit rates, returns, and Brier / ECE calibration</em></p>
    </td>
  </tr>
</table>

---

## 🧠 Agent Architecture & Workflows

```mermaid
flowchart TD
    S["Target Symbol / Market / as_of Date / Horizon (7·20·60d)"] --> A

    subgraph A["1. Analyst Team (Parallel Batch, Selectable)"]
        A1["Market Technical Analyst"]
        A2["Fundamentals Analyst"]
        A3["Financial News Analyst"]
        A4["Social Sentiment Analyst"]
        A5["China Market Analyst"]
        A6["Short-Term Capital Analyst"]
    end

    A --> B

    subgraph B["2. Research Debate (Alternating Multi-Round, Optional)"]
        B1["Bull Researcher"] <-->|"Equal Turns"| B2["Bear Researcher"]
        B1 --> B3["Research Manager"]
        B2 --> B3
    end

    B --> C["3. Trader Execution Plan (Optional)"]
    C --> D

    subgraph D["4. Risk Debate (3 Perspectives, Optional)"]
        D1["Risky / Safe / Neutral Analysts"] --> D2["Chief Risk Officer"]
    end

    D --> E["5. Summary Report (Optional)"]
    E --> F["Verification → Settlement → Post-Mortem → Knowledge Feedback"]
```

### Built-in Workflows (`config/seeds/workflows.json`)

| Slug | Purpose |
|---|---|
| `default-4stage` | Full pipeline: parallel analysts → Bull/Bear debate → trader plan → risk debate → summary |
| `quick-2stage` | Fast run: Market + Short-Term Capital analysts → trader plan → summary |
| `flow-screening` | Strategy / DSL screening execution with persisted run history |
| `flow-verification` | Point-in-time outcome scoring and manual review |
| `flow-review-learning` | Convert verifications into post-mortems and pending knowledge entries |

### Multi-Market Data Sources (`app/data/sources/`)

| Market | Integrated Sources | Notes |
|---|---|---|
| **CN (A-Shares)** | Tushare, AKShare, BaoStock, Eastmoney | Enabled by default with automatic fallback & circuit breaking |
| **HK** | Tushare HK, AKShare HK, Tencent HK, yfinance HK | Enable unified ingest with `HK_UNIFIED_ENABLED=true` |
| **US** | Tushare US, Finnhub, Alpha Vantage, yfinance | Enable unified ingest with `US_UNIFIED_ENABLED=true` |

All consumers read normalized collections (`symbol`, `trade_date`, `data_source`) strictly through `DataInterface` — never calling external source APIs directly as ad-hoc fallbacks.

---

## 🛠 Tech Stack

- **Backend**: FastAPI, Uvicorn, Pydantic v2, APScheduler, SSE + WebSocket
- **Frontend**: Vue 3, TypeScript, Element Plus, Pinia, Vue Router 4, ECharts, Vue Flow, Vite
- **LLM & Orchestration**: Custom Spec workflow engine, native Anthropic & OpenAI SDKs, official `mcp` SDK, Agent Skills
- **Storage**: MongoDB 7.0 (Motor), Redis 7, ChromaDB
- **Model Providers**: Dynamically configured in Web UI (`Settings → LLM`) — works with any Anthropic or OpenAI-compatible endpoint (DeepSeek, Qwen, Claude, OpenAI, Gemini, Volcano Ark, SiliconFlow, OpenRouter, Ollama / vLLM, etc.)

---

## 🚀 Quick Start

### Production — Prebuilt Docker Images (Recommended)

```bash
mkdir -p data
cp .env.example data/.env
# Edit data/.env (change MONGODB_PASSWORD, REDIS_PASSWORD, INITIAL_ADMIN_PASSWORD, and optionally TUSHARE_TOKEN)
vi data/.env

docker compose --env-file data/.env up -d
```

- Open `http://localhost:8080` (default login `admin` / `admin123` unless changed in `data/.env`).
- Configure your LLM API keys in **Settings → LLM**, then sync market data in **Data Center** before running analyses.
- Back up or migrate by stopping containers (`down`) and copying `data/` + `docker-compose.yml`.

### Production — Build from Source

```bash
mkdir -p data
cp .env.example data/.env
docker compose -f docker-compose.build.yml --env-file data/.env up -d --build
```

### Development & Testing

```bash
# Hot-reload stack: backend uvicorn --reload + frontend Vite HMR + MongoDB + Redis
cp .env.example .env
docker compose -f docker-compose.dev.yml up --build -d
# Frontend: http://localhost:3000 | API docs: http://localhost:8000/docs

# Host tests (Miniconda only; tests use real containerized MongoDB/Redis, no mocks)
docker compose -f docker-compose.dev.yml up -d mongodb redis
conda create -n tradingagents python=3.12 -y
conda activate tradingagents
pip install -e .
python -m pytest tests/ -v --tb=short
```

---

## 📚 Documentation

> Detailed design documents are primarily written in Chinese.

- [Production Deployment Guide](./docs/deployment.md)
- [Agent Workflow Overview](./docs/智能体工作流程.md)
- [How to Add a Workflow](./docs/how-to-add-workflow.md)
- [Skill Architecture](./docs/skill-architecture.md)
- [Multi-Market Data Architecture](./docs/全市场股票数据架构设计文档.md)
- [Investment Horizon Propagation](./docs/投资期限贯通.md)
- [Design Specifications (`docs/design/`)](./docs/design/)
- [Contributing Guide](./CONTRIBUTING.md)

---

## 💬 Community & Contributing

- **Live Demo**: [http://nas.aonas.cn:3000/dashboard](http://nas.aonas.cn:3000/dashboard)
- **Issues**: [GitHub Issues](https://github.com/BG8CFB/TradingAgents-CN/issues)
- **Discussions**: [GitHub Discussions](https://github.com/BG8CFB/TradingAgents-CN/discussions)
- **Contributing**: See [CONTRIBUTING.md](./CONTRIBUTING.md) for setup, architecture contracts, and PR guidelines.

---

## 📄 License

This repository uses a **mixed license**:

- **Apache License 2.0** — all files except `app/` and `frontend/` (see [LICENSE](./LICENSE))
- **Proprietary License** — see [app/LICENSE](./app/LICENSE) and [frontend/LICENSE](./frontend/LICENSE)

---

## 🙏 Acknowledgments

Based on [TradingAgents](https://github.com/TauricResearch/TradingAgents) by Tauric Research. Maintained and enhanced by [BG8CFB](https://github.com/BG8CFB) and community contributors.

---

<div align="center">

**If you find this project helpful, please give it a Star!**

[Back to top](#tradingagents-cn) · [简体中文 README](./README.md)

</div>
