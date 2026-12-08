# evc

커밋되지 않은 코드 변경에 대해 **실행으로 확인한 사실**을, 일이 벌어지는 자리(에이전트의 작업 흐름, 편집기의 해당 줄)에 놓는 도구다. LLM을 쓰지 않는다.

```
error[crash] src/cart/core.py:35  average_unit_price: 기준 버전에서 정상이던 입력이 예외를 낸다 (테스트는 통과한다)
    입력 {'items': '[Item(price=10, qty=0)]'}
    기준 0
    변경 raises ZeroDivisionError: integer division or modulo by zero
confirm[pinned] src/cart/core.py:27  변경 전 테스트 1개가 실패하고, 이 변경은 그 테스트도 고쳤다: test_total_bulk. ...
changed src/cart/core.py:27  total: 기록된 호출 6개 중 1개에서 결과가 달라졌다
    입력 {'items': '[Item(price=100, qty=12), Item(price=50, qty=3)]'}  기준 1350  변경 1230
unverified src/cart/report.py:14  export_csv: 변경 전 테스트가 이 함수를 실행하지 않는다. 동작을 비교할 수 없다
```

규칙은 하나다. **변경 전 테스트가 기준이다.** 변경과 함께 고친 테스트는 증거로 세지 않는다.

![VS Code에서 본 evc](docs/img/vscode-inline.png)

## 상태

최소 PoC다. 네 번 개정했다([CHANGELOG.md](CHANGELOG.md)). 자동 테스트(Python 41개, 확장 13개), 실제 저장소 15개의 커밋 60개 재생, 실제 VS Code 서버 화면으로 확인했다. 측정 결과는 [docs/RESULTS.md](docs/RESULTS.md)에, 동작 명세는 [docs/SPEC.md](docs/SPEC.md)에 있다. 실제 Claude Code 세션 안의 hook과 데스크톱 편집기에서는 아직 확인하지 못했다. 독립 프로젝트로 키울지는 2주 직접 사용 평가로 정한다([GUIDE.md](GUIDE.md) 3절).

## 빨리 써 보기

```bash
pip install -e .
```

```bash
python3 fixtures/make_demo.py /tmp/demo-cart
```

```bash
cd /tmp/demo-cart && python3 -m venv .venv && .venv/bin/pip install -q pytest && evc check
```

자기 프로젝트에 붙이려면 그 저장소에서:

```bash
evc init --claude
```

편집기에는 확장을 설치한다.

```bash
python3 vscode/package_vsix.py && code --install-extension vscode/evc-0.3.0.vsix
```

## 구성

| 경로 | 내용 |
| --- | --- |
| `evc/` | MVP. 검사 엔진 하나와 표면 넷: `evc check`, Claude Code hook, `evc watch`(VS Code problem matcher), `evc lsp` |
| `vscode/` | VS Code 확장. 밑줄, 함수 위 증거 한 줄, 줄 표시, 상태 표시줄, 빠른 수정 |
| `tests/` | `evc/`의 end-to-end 테스트 |
| `fixtures/` | 직접 만든 연습용 저장소 |
| `evc0/` | 0단계 측정 장치. 실제 저장소 20개에서 가설을 잰 스파이크 |
| `results/` | 측정 결과 원본 |
| `microvm/` | 남의 코드를 격리 실행하는 microVM 이미지 빌드, 네트워크 스크립트 |
| `docs/` | 동작 명세(`SPEC.md`), 측정 결과(`RESULTS.md`), 구현 계획서 v1(증거 컴파일러)과 v2(인라인 MVP) |
| [GUIDE.md](GUIDE.md) | 사용법, 2주 평가 방법, microVM 학습 안내 |

## 요구 사항

- git, Linux 또는 macOS
- 대상 프로젝트의 테스트를 돌리는 Python 3.12 이상과 pytest
- microVM을 쓰려면 KVM이 있는 x86_64 Linux와 Firecracker. KVM이 없으면 QEMU로 대체할 수 있다

## 테스트

```bash
python -m pytest tests -q
```

```bash
node --test vscode/test/extension.test.js
```
