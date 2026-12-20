#!/bin/bash
# GT-1000 Connector installer. Double-click this file.
cd "$(dirname "$0")" || exit 1

finish() {
  echo
  read -r -p "Press Return to close this window. " _
  exit "$1"
}

is_good_python() {
  [ -x "$1" ] && "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1
}

PY=""
for p in /opt/homebrew/bin/python3 /usr/local/bin/python3 \
         /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
  if is_good_python "$p"; then PY="$p"; break; fi
done
# /usr/bin/python3 only works once Apple's command line tools are installed.
# Running it without them opens an install pop-up, so check first.
if [ -z "$PY" ] && xcode-select -p >/dev/null 2>&1 && is_good_python /usr/bin/python3; then
  PY=/usr/bin/python3
fi

if [ -z "$PY" ]; then
  echo "Python 3 wasn't found on this Mac."
  echo
  echo "Do one of these, then double-click Install.command again:"
  echo "  1. Download and install Python from https://www.python.org/downloads/"
  echo "  2. Or open Terminal, type:  xcode-select --install  and follow the pop-up."
  finish 1
fi

GT_PYTHON="$PY" "$PY" -I tools/install.py
finish $?
