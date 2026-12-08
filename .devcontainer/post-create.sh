#!/usr/bin/env bash
set -euo pipefail

# Enable Corepack and make pnpm available for JS/TS workspaces.
corepack enable || true
corepack prepare pnpm@latest --activate || true

python -m pip install --upgrade pip uv

uv sync

# Tokenizer data used by the readability evaluator (not shipped with the nltk package).
(cd services/api && uv run python -m nltk.downloader punkt_tab)

echo "Devcontainer setup complete."
