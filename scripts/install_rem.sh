#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

REM_VERSION="${REM_VERSION:-v0.3.0}"
REM_INSTALL_FORCE="${REM_INSTALL_FORCE:-0}"

os_name="$(uname -s | tr '[:upper:]' '[:lower:]')"
arch_name="$(uname -m)"
case "${arch_name}" in
  x86_64|amd64) arch_name="amd64" ;;
  aarch64|arm64) arch_name="arm64" ;;
  i386|i686) arch_name="386" ;;
  *)
    echo "[ERROR] unsupported architecture: ${arch_name}" >&2
    exit 1
    ;;
esac

case "${os_name}" in
  linux|darwin) ;;
  *)
    echo "[ERROR] unsupported OS: ${os_name}" >&2
    exit 1
    ;;
esac

asset="rem_${os_name}_${arch_name}"
download_url="${REM_DOWNLOAD_URL:-https://github.com/chainreactors/rem/releases/download/${REM_VERSION}/${asset}}"
target_dir="${PROJECT_ROOT}/bin"
target="${target_dir}/rem"
tmp_file="$(mktemp)"
trap 'rm -f "${tmp_file}"' EXIT

mkdir -p "${target_dir}"

if [[ -x "${target}" && "${REM_INSTALL_FORCE}" != "1" ]]; then
  echo "[INFO] rem already installed: ${target}"
  "${target}" -h 2>&1 | sed -n '1,20p' || true
  exit 0
fi

echo "[INFO] downloading rem ${REM_VERSION}: ${download_url}"
if command -v curl >/dev/null 2>&1; then
  curl -fL --retry 5 --retry-delay 2 --connect-timeout 20 --max-time 300 "${download_url}" -o "${tmp_file}"
elif command -v wget >/dev/null 2>&1; then
  wget -O "${tmp_file}" "${download_url}"
else
  echo "[ERROR] neither curl nor wget is available" >&2
  exit 1
fi

chmod 755 "${tmp_file}"
mv "${tmp_file}" "${target}"
echo "[INFO] installed rem: ${target}"
"${target}" -h 2>&1 | sed -n '1,20p' || true
