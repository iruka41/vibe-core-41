: << 'CMDBLOCK'
@echo off
setlocal
set "PYTHONUTF8=1"
set "VIBE_PY="
py -3 -S -c "import sys; sys.exit(1 if sys.version_info[0] in (0, 1, 2) else 0)" <NUL >NUL 2>&1 && set "VIBE_PY=py -3"
if not defined VIBE_PY python -S -c "import sys; sys.exit(1 if sys.version_info[0] in (0, 1, 2) else 0)" <NUL >NUL 2>&1 && set "VIBE_PY=python"
if not defined VIBE_PY python3 -S -c "import sys; sys.exit(1 if sys.version_info[0] in (0, 1, 2) else 0)" <NUL >NUL 2>&1 && set "VIBE_PY=python3"
if not defined VIBE_PY (
    1>&2 echo [vibe-core-41 hook] ERROR: Python 3 executable not found ^(tried: py -3, python, python3^).
    exit /b 1
)
%VIBE_PY% -S %*
exit /b %ERRORLEVEL%
CMDBLOCK
export PYTHONUTF8=1
PY=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -S -c "import sys; sys.exit(1 if sys.version_info[0] in (0, 1, 2) else 0)" </dev/null >/dev/null 2>&1; then
        PY="$candidate"
        break
    fi
done
if [ -z "$PY" ]; then
    printf '%s\n' "[vibe-core-41 hook] ERROR: Python 3 executable not found (tried: python3, python)." >&2
    exit 1
fi
exec "$PY" -S "$@"
