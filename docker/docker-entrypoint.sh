#!/bin/bash
set -e

# Docker entrypoint: fix volume permissions then drop to appuser
#
# Volume-mounted directories (bind mount or named volume) may be owned by root
# when created by the host OS or a previous container. This script runs as root
# at startup, fixes ownership, prints first-run guidance, then drops privileges
# to appuser before executing the application command.

# ── 首次启动配置检测日志（仅 root 阶段打印，便于排查） ──
if [ -z "$JWT_SECRET" ] && [ -z "$CSRF_SECRET" ]; then
    echo "═══════════════════════════════════════════════════════════"
    echo "  ℹ️  Security secrets not provided via environment"
    echo "      SecretService will auto-generate and persist them on first start."
    echo "      To customize, create a .env file in the deploy directory."
    echo "      Template: deploy/.env.example"
    echo "═══════════════════════════════════════════════════════════"
fi

if [ -n "$INITIAL_ADMIN_PASSWORD" ] && [ "$INITIAL_ADMIN_PASSWORD" = "admin123" ]; then
    echo "  ⚠️  Using default admin password 'admin123' — change it immediately after first login."
fi

if [ "$(id -u)" = "0" ]; then
    mkdir -p /app/runtime /app/config

    # 宿主机绑定挂载的 config 首次为空时，从镜像内副本补齐静态配置
    if [ -d /app/config.default ]; then
        cp -an /app/config.default/. /app/config/ 2>/dev/null || true
        # 内置种子随镜像升级刷新；用户可改配置不覆盖
        if [ -f /app/config.default/seeds/agents.json ]; then
            mkdir -p /app/config/seeds
            cp -f /app/config.default/seeds/agents.json /app/config/seeds/agents.json
            if [ -f /app/config.default/seeds/workflows.json ]; then
                cp -f /app/config.default/seeds/workflows.json /app/config/seeds/workflows.json
            fi
        fi
    fi

    # Fix ownership of volume-mounted directories
    chown -R appuser:appuser /app/runtime /app/config 2>/dev/null || true

    # Drop to appuser and execute the command (CMD or compose override)
    exec runuser -u appuser -- "$@"
fi

# Already running as non-root user — just execute the command
exec "$@"
