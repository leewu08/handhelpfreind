Handsfriend 연결 도우미 (Windows, experimental)

1. Install Python 3.11+ for Windows, including the py launcher.
2. Double-click build.bat. The EXE will be in dist\HandsfriendHelper.exe.
3. New browser mode: launch directly.
4. Existing Chrome mode: close Chrome and launch a separate debugging Chrome profile:
   "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="%LOCALAPPDATA%\HFChromeDebug"
   Sign in and open Handsfriend in that window before clicking Start.

Only clicks the visible '새로운 상대 찾기' button after the visible '대화가 종료됐어요.' message.
It does not send messages or bypass site protections. This has not been validated against the live site; button selectors may need adjustment.
The Stop button ends monitoring. Follow the site's terms and rate limits.
