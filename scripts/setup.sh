#!/usr/bin/env bash
set -euo pipefail

missing=()
for command in uv bun ffmpeg ffprobe; do
  command -v "$command" >/dev/null 2>&1 || missing+=("$command")
done

if ((${#missing[@]})); then
  echo "Dependências de sistema ausentes: ${missing[*]}" >&2
  echo "Arch/Omarchy: sudo pacman -S --needed uv bun ffmpeg" >&2
  echo "Outras distros: instale uv (https://docs.astral.sh/uv/), bun (https://bun.sh/) e ffmpeg." >&2
  exit 1
fi

uv sync --group dev
echo
echo "Setup concluído. Inicie com: uv run meet"
