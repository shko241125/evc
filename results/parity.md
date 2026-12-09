| 결함 | rust | python | python+mypy | typescript | go |
| --- | --- | --- | --- | --- | --- |
| F1 틀린 타입을 돌려준다 (테스트가 지나는 경로) | 컴파일 오류 E0308 | 차단 (regress) | 차단 (compile, regress) | 차단 (compile, regress) | 차단 (compile, regress) |
| F2 틀린 타입을 돌려준다 (테스트가 지나지 않는 경로) | 컴파일 오류 E0308 | 알림 (suspect, unverified) | 차단 (compile) | 차단 (compile) | 차단 (compile, regress) |
| F3 함수의 매개변수를 늘리고 호출하는 쪽은 그대로 둔다 | 컴파일 오류 E0061 | 차단 (regress) | 차단 (compile, regress) | 차단 (compile) | 차단 (compile, regress) |
| F4 계산이 틀린다 (테스트가 지나는 경로) | 테스트 실패 | 차단 (regress) | 차단 (regress) | 차단 (regress) | 차단 (regress) |
| F5 출력이 달라진다 (테스트가 지나지 않는 경로) | — | 알림 (unverified) | 알림 (unverified) | 알림 (unverified) | 알림 (unverified) |
| F6 빈 입력을 막던 검사를 지운다 | 테스트 실패 | 차단 (crash) | 차단 (crash) | — | 차단 (regress) |
| F7 값이 없을 수 있는 결과를 확인 없이 쓴다 | 컴파일 오류 E0609 | 알림 (suspect) | 차단 (compile) | 차단 (compile) | — |
| F8 계산을 바꾸고 테스트의 기대값도 맞춰 고친다 | — | 사람 확인 (pinned) | 사람 확인 (pinned) | 사람 확인 (pinned) | 사람 확인 (pinned) |

| | rust | python | python+mypy | typescript | go |
| --- | ---: | ---: | ---: | ---: | ---: |
| 무언가 알려 준 결함 (8개 중) | 6 | 8 | 8 | 7 | 7 |
| 그중 멈춰 세운 것 (차단 또는 사람 확인) | 6 | 5 | 7 | 6 | 6 |
| 테스트만 돌렸을 때 실패한 결함 |  | 3 | 3 | 2 | 5 |
| 검사 한 번의 중앙값 (초) | 0.21 | 0.88 | 0.88 | 0.60 | 0.47 |
