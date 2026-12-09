# evc for VS Code

커밋되지 않은 변경에 대해 `evc check`가 확인한 사실을 편집기의 해당 줄에 보여 준다. 확장 자체에는 검사 로직이 없다. `evc` 명령이 설치되어 있어야 한다.

| 표시 | 내용 |
| --- | --- |
| 밑줄과 Problems | 깨진 변경 전 테스트, 테스트가 못 본 새 예외, 약화된 테스트, 달라진 결과, 실행 증거가 없는 코드 |
| 함수 위 한 줄 (CodeLens) | 그 함수의 증거 요약. 누르면 입력과 전후 값이 나온다 |
| 줄 왼쪽 표시 | 고친 줄이 변경 전 테스트로 실행됐으면 실선, 아니면 점선 |
| 상태 표시줄 | 차단·확인 필요 건수. 검사 중이면 회전 표시 |
| 빠른 수정 | 확인 필요 항목을 "의도한 변경"으로 닫는다 (`evc ack`) |

Python 파일이 디스크에서 바뀌면 다시 검사한다. 이 편집기에서 저장한 것이든 에이전트가 터미널에서 고친 것이든 같다.

## 설치

```bash
python3 vscode/package_vsix.py
```

```bash
code --install-extension vscode/evc-0.4.0.vsix
```

VS Code, Cursor, VSCodium, code-server처럼 VS Code 확장을 받는 편집기에서 쓸 수 있다.

## 설정

| 설정 | 기본값 | 뜻 |
| --- | --- | --- |
| `evc.command` | `evc` | 실행 명령. 예: `python3 -m evc` |
| `evc.python` | (비움) | 프로젝트 테스트를 돌릴 Python. 비우면 `.venv/bin/python`, `python3` 순 |
| `evc.budgetSeconds` | 60 | 테스트 실행 한 번의 시간 한도 |
| `evc.runOnChange` | true | 파일이 바뀌면 자동 검사 |
| `evc.showCodeLens` | true | 함수 위 요약 |
| `evc.showLineEvidence` | true | 줄 왼쪽 실행 표시 |

## 시험

```bash
node --test vscode/test/extension.test.js
```

실제 `evc` 명령을 연습용 저장소에 돌리고, 확장이 그린 것을 VS Code API 대역으로 기록해 확인한다.
