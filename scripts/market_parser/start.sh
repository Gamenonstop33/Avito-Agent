#!/bin/sh
# Виртуальный экран + браузер с управлением только с этого сервера (127.0.0.1:9222). Удалённый экран для входа руками —
# x11vnc только на 127.0.0.1:5900 (заходить через ssh -L). Браузер — Яндекс (по умолчанию) или BROWSER=chrome
# (профиль chrome-profile с расширением b2b-help; в Авито там не входить — парсер ходит не из аккаунта магазина).
pgrep -x Xvfb >/dev/null || (Xvfb :99 -screen 0 1366x1000x24 >/tmp/xvfb.log 2>&1 &)
sleep 2
pgrep -x x11vnc >/dev/null || x11vnc -display :99 -localhost -rfbport 5900 -forever -shared -nopw -bg -o /tmp/x11vnc.log >/dev/null 2>&1
if ! pgrep -f "remote-debugging-port=9222" >/dev/null; then
  if [ "$BROWSER" = chrome ]; then
    BIN=google-chrome; PROFILE=/root/parser/chrome-profile
  else
    BIN=/opt/yandex/browser/yandex_browser; PROFILE=/root/parser/profile
  fi
  DISPLAY=:99 setsid $BIN --no-sandbox --no-first-run --no-default-browser-check --window-size=1366,1000 \
    --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir=$PROFILE \
    about:blank >/tmp/browser.log 2>&1 < /dev/null &
  sleep 8
fi
curl -s http://127.0.0.1:9222/json/version | head -3
