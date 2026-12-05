#!/bin/bash
# 더블클릭하면 초가삼간 서버를 켜고 브라우저를 엽니다. 끄려면 이 창을 닫으세요.
cd "$(dirname "$0")" || exit 1
URL="http://localhost:8766"

if curl -s --max-time 1 http://127.0.0.1:8766/api/status >/dev/null 2>&1; then
  echo "이미 켜져 있어요. 브라우저만 엽니다."
  open "$URL"
  sleep 2
  exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3가 설치되어 있지 않아요. 터미널에서 'xcode-select --install'을 먼저 실행해 주세요."
  read -r -p "엔터를 누르면 닫혀요" _
  exit 1
fi

echo "초가삼간을 시작합니다... (끄려면 이 창을 닫으세요)"
( sleep 2; open "$URL" ) &
python3 -u server.py
echo "서버가 멈췄어요. 위 메시지를 확인하세요."
read -r -p "엔터를 누르면 닫혀요" _
