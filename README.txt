Handsfriend 연결 도우미 (Windows 실험용)

1. 설치 및 실행

Windows용 Python 3.11 이상을 설치합니다. (py 실행 프로그램 포함)

build.bat 파일을 더블클릭하여 실행 파일을 생성합니다.

빌드가 완료되면 dist\HandsfriendHelper.exe 파일이 생성됩니다.

2. 브라우저 연결 방법

새 브라우저 모드

프로그램을 실행하여 새 브라우저를 직접 엽니다.

기존 Chrome 연결 모드

실행 중인 Chrome을 모두 종료합니다.

다음 명령어로 디버깅용 Chrome을 실행합니다.

"C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="%LOCALAPPDATA%\HFChromeDebug"

새로 열린 Chrome에서 Handsfriend에 로그인하고 사이트를 엽니다.

연결 도우미에서 시작(Start) 버튼을 누릅니다.

3. 주요 기능

화면에 '대화가 종료됐어요.' 메시지가 표시되면 대화 종료를 감지합니다.

이후 '새로운 상대 찾기' 버튼이 보일 때만 자동으로 클릭합니다.

중지(Stop) 버튼을 누르면 자동 감시를 종료합니다.

4. 주의사항

이 설명에 따르면 메시지 자동 전송 기능은 지원하지 않습니다.

사이트의 보안 기능을 우회하지 않습니다.

실제 Handsfriend 사이트에서 정상 작동하는지 검증되지 않았습니다.

사이트 구조가 변경되면 버튼 선택자 수정이 필요할 수 있습니다.

사이트 이용약관과 요청 빈도 제한을 준수해야 합니다.
