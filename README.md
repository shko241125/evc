# evc

커밋되지 않은 코드 변경에 대해 **실행으로 확인한 사실**을, 일이 벌어지는 자리(에이전트의 작업 흐름, 편집기의 해당 줄)에 놓는 도구다. LLM을 쓰지 않는다.

두 가지를 HEAD와 변경에 각각 묻고 차이만 보고한다. 프로젝트의 컴파일러가 받아들이는가, 그리고 변경 전 테스트가 여전히 통과하는가.

```
error[E0002]: not enough arguments in call to cart.Label
 --> report/report.go:6
  |
6 |     return cart.Label(it)
  |     ^^^^^^^^^^^^^^^^^^^^^ 변경 전에는 없던 오류
  |
  = 검사 도구: go vet
  = 이 파일은 고치지 않았다. 다른 파일의 변경이 이 오류를 만들었다
  = help: 오류를 고친다. 변경 전부터 있던 오류는 여기에 나오지 않는다
  = compile · id c21e8075 · 설명: evc explain E0002

error[E0004]: average_unit_price: 기준 버전에서 정상이던 입력이 예외를 낸다 (테스트는 통과한다)
  --> src/cart/core.py:35
   |
35 | def average_unit_price(items):
   | ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ 같은 입력에서 이제 예외가 난다
   |
   = 입력 {'items': '[Item(price=10, qty=0)]'}
   = 기준 0
   = 변경 raises ZeroDivisionError: integer division or modulo by zero
   = help: 위 입력을 다시 처리하게 고친다. 예외가 의도라면 그 입력을 검증하는 테스트를 고친다
   = crash · id b3e12309 · 설명: evc explain E0004
```

규칙은 하나다. **변경 전 테스트가 기준이다.** 변경과 함께 고친 테스트는 증거로 세지 않는다.

| 언어 | 컴파일러가 새로 낸 오류 | 변경 전 테스트의 실패 | 실행되지 않은 고친 줄 | 호출 하나하나의 비교 |
| --- | --- | --- | --- | --- |
| Python | mypy (프로젝트가 설정한 경우) | pytest | 예 | 예 |
| Go | `go vet` | `go test` | 예 | 아직 |
| TypeScript, JavaScript | `tsc` | `node --test`, vitest, jest | `node --test`에서 | 아직 |
| Rust (Cargo) | `cargo check` (rustc의 코드, 위치, 제안 포함) | `cargo test` | 아직 | 아직 |
| C, C++ | `gcc`, `g++` (번역 단위 하나씩, `compile_commands.json`이 있으면 그 플래그) | 계약으로 | 아직 | 아직 |
| Java | `javac` (고친 파일과 그것을 부르는 파일) | 계약으로 | 아직 | 아직 |

테스트가 없는 단일 파일 프로그램에는 **계약**을 둘 수 있다. `range.c` 옆의 `range.c.contract.json`에 입력과 기대값을 몇 개 적어 commit해 두면, 다음 변경부터 evc가 변경 전 코드와 변경 뒤 코드에 같은 입력을 넣어 본다. 변경 전에는 맞고 변경 뒤에는 어긋나면 차단한다. 계약도 HEAD의 것을 읽는다. 코드와 기대값을 같이 고쳐서는 통과하지 못한다. 파일 형식은 [InlineContracts](https://github.com/shko241125/InlineContracts)와 같다.

컴파일러가 고칠 곳을 제안하면(rustc의 기계 적용 가능한 제안, gcc의 fix-it) `evc fix`가 그 제안을 변경의 사본에 적용해 컴파일러에 다시 묻고, 그 오류가 사라지고 새 오류가 없을 때만 "확인됨"이라 한다. `evc fix --apply`가 확인된 것만 쓴다.

evc가 무엇을 실행해도 되는지도 정할 수 있다. `evc check --static`(또는 `evc.toml`의 `[execution] mode = "static"`)은 프로젝트의 코드를 실행하지 않는다. 테스트, 계약, 빌드 스크립트를 돌리는 컴파일러(cargo)를 보류하고, 무엇을 보류했는지 말한다. 보류한 검사는 통과로 세지 않는다.

Python에서는 테스트가 끝난 뒤 **남는 자원**도 잰다. 테스트는 모두 통과하는데 파일, 스레드, 프로세스, 메모리가 변경 전보다 더 남으면 알린다(`leak`, `growth`).

발견의 무게는 저장소의 `evc.toml`로 정한다. 종류마다 끔, 조언, 제한(사람이 풀어야 함), 강제(고쳐야 함) 가운데 하나를 고르고, 사람과 AI agent와 CI에 다르게 줄 수 있다. 정책은 마지막 commit의 것을 읽으므로 변경이 스스로의 규칙을 낮추지 못한다. 지금 적용되는 단계는 `evc rules`로 본다.

```toml
[profile.agent]        # agent가 일할 때는 더 엄격하게
leak = "enforce"
unverified = "restrict"
```

목표는 주요 언어에서 Rust 컴파일러와 같거나 더 나은 검사 능력과 도움이다. 지금 어디까지 왔는지는 [docs/RESULTS.md](docs/RESULTS.md) 5절의 비교표에, 남은 일은 [docs/plan-v3-rust-parity.md](docs/plan-v3-rust-parity.md)에 있다.

![VS Code에서 본 evc](docs/img/vscode-inline.png)

## 상태

PoC다. 일곱 번 개정했다([CHANGELOG.md](CHANGELOG.md)). Python 쪽은 자동 테스트, 실제 저장소 15개의 커밋 60개 재생, 실제 VS Code 서버 화면으로 확인했다. Go, TypeScript, Rust, C, C++, Java 쪽은 직접 만든 예제와 자동 테스트로만 확인했다. C, C++, Java는 빌드 도구 없이 파일 단위로만 본다. vitest와 jest는 실제로 실행해 보지 못했다. 동작 명세는 [docs/SPEC.md](docs/SPEC.md)에 있다. 실제 Claude Code 세션 안의 hook과 데스크톱 편집기에서도 아직 확인하지 못했다. 독립 프로젝트로 키울지는 2주 직접 사용 평가로 정한다([GUIDE.md](GUIDE.md) 3절).

## 데모 영상

[30초 데모 (0.5.0, 한국어 자막)](demo/evc-0.5.0-demo.mp4): 테스트가 끝나도 남는 파일 핸들을 찾고, 같은 발견이 사람에게는 확인, 에이전트에게는 차단이 되며, 예외 주석이 다시 확인 대상이 되는 과정. 화면의 터미널 내용은 실제 CLI 출력이다. 만드는 법은 [demo/video](demo/video/README.md).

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
python3 vscode/package_vsix.py && code --install-extension vscode/evc-0.6.0.vsix
```

## 구성

| 경로 | 내용 |
| --- | --- |
| `evc/` | 검사 엔진(`engine.py`는 Python, `langs.py`와 `outcomes.py`는 다른 언어)과 표면 넷: `evc check`, Claude Code hook, `evc watch`(VS Code problem matcher), `evc lsp` |
| `bench/` | Rust를 기준선으로 한 비교 측정, 언어별로 컴파일러를 직접 부른 것과의 비교(`languages.py`) |
| `vscode/` | VS Code 확장. 밑줄, 함수 위 증거 한 줄, 줄 표시, 상태 표시줄, 빠른 수정 |
| `tests/` | `evc/`의 end-to-end 테스트 |
| `fixtures/` | 직접 만든 연습용 저장소 |
| `evc0/` | 0단계 측정 장치. 실제 저장소 20개에서 가설을 잰 스파이크 |
| `results/` | 측정 결과 원본 |
| `microvm/` | 남의 코드를 격리 실행하는 microVM 이미지 빌드, 네트워크 스크립트 |
| `docs/` | 동작 명세(`SPEC.md`), 측정 결과(`RESULTS.md`), 구현 계획서 v1(증거 컴파일러), v2(인라인 MVP), v3(여러 언어, Rust 기준선), v4(InlineContracts에서 가져온 것) |
| [GUIDE.md](GUIDE.md) | 사용법, 2주 평가 방법, microVM 학습 안내 |

## 요구 사항

- git, Linux 또는 macOS
- `evc` 자체는 Python 3.12 이상에서 돈다
- Python 프로젝트: 그 프로젝트의 테스트를 돌리는 Python 3.12 이상과 pytest
- Go 프로젝트: 저장소 루트의 `go.mod`와 `go`
- TypeScript, JavaScript 프로젝트: 저장소 루트의 `package.json`과 Node 22 이상
- Rust 프로젝트: `Cargo.toml`과 `cargo`. C, C++: `gcc`, `g++`. Java: `javac`(계약을 실행하려면 `java`도)
- microVM을 쓰려면 KVM이 있는 x86_64 Linux와 Firecracker. KVM이 없으면 QEMU로 대체할 수 있다

## 테스트

```bash
python -m pytest tests -q
```

```bash
node --test vscode/test/extension.test.js
```
