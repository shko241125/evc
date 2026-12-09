# evc 사용·평가 안내서

이 문서는 세 가지를 다룬다. `evc`를 써 보는 방법, 이 프로젝트가 독립 프로젝트로 설 수 있는지 직접 판정하는 방법, 그리고 격리 실행에 쓰는 microVM을 배우면서 돌려 보는 방법이다.

읽는 순서는 1절(5분 체험) → 2절(내 프로젝트에 붙이기) → 3절(2주 평가)이다. 4절(microVM)은 따로 읽어도 된다.

## 0. 무엇이 들어 있나

| 디렉터리 | 내용 | 상태 |
| --- | --- | --- |
| `evc/` | 인라인 MVP. 커밋 전 변경에 대해 실행 증거를 내는 엔진 하나와 표면(CLI, Claude Code hook, problem matcher, LSP) | 자동 테스트 통과 |
| `vscode/` | VS Code 확장. 밑줄, CodeLens, 줄 표시, 상태 표시줄, 빠른 수정 | 자동 테스트 통과, 실제 VS Code 서버 화면에서 확인 |
| `docs/SPEC.md` | 동작 명세와 검증표 | |
| `evc0/` | 0단계 측정 장치. 실제 저장소 20개에서 가설을 잰 스파이크 | 측정 완료, 결과는 `results/` |
| `microvm/` | microVM guest 이미지 빌드와 네트워크 스크립트 | QEMU `microvm`으로 검증, Firecracker 실행기는 미검증 |
| `fixtures/` | 직접 만든 연습용 저장소 | |
| `tests/` | `evc/`의 end-to-end 테스트 | |

`evc`는 LLM을 쓰지 않는다. 전부 결정적 검사다.

요구 사항은 Linux 또는 macOS, git, Python 3.12 이상, 그리고 대상 프로젝트의 가상환경에 pytest다. 동작 비교가 `sys.monitoring`(Python 3.12에 추가)을 쓰기 때문이다.

설치:

```bash
pip install -e .
```

## 1. 5분 체험

커밋되지 않은 변경이 들어 있는 연습용 저장소를 만든다.

```bash
python3 fixtures/make_demo.py /tmp/demo-cart
```

```bash
cd /tmp/demo-cart && python3 -m venv .venv && .venv/bin/pip install -q pytest
```

```bash
evc check
```

HEAD는 장바구니 계산 라이브러리이고, 작업 트리에는 "10개 이상 구매하면 10% 할인"을 구현한 변경이 있다. 에이전트가 제출할 법한 변경으로, 의도한 동작 변화 하나와 문제 넷이 섞여 있다. 출력은 다음과 같다.

```
error[crash] src/cart/core.py:35  average_unit_price: 기준 버전에서 정상이던 입력이 예외를 낸다 (테스트는 통과한다)  (b3e12309)
    입력 {'items': '[Item(price=10, qty=0)]'}
    기준 0
    변경 raises ZeroDivisionError: integer division or modulo by zero
    운반한 테스트 tests/test_report.py::test_summary_of_empty_lines_does_not_break
confirm[pinned] src/cart/core.py:27  변경 전 테스트 1개가 실패하고, 이 변경은 그 테스트도 고쳤다: test_total_bulk. ...  (23b16ac9)
confirm[integrity] tests/test_core.py:20  테스트 test_average 이(가) 삭제됐다  (da78bbe3)
changed src/cart/core.py:27  total: 기록된 호출 6개 중 1개에서 결과가 달라졌다  (7c7f304d)
    입력 {'items': '[Item(price=100, qty=12), Item(price=50, qty=3)]'}  기준 1350  변경 1230
unverified src/cart/report.py:14  export_csv: 변경 전 테스트가 이 함수를 실행하지 않는다. 동작을 비교할 수 없다  (5290c455)
evc: FAIL. 차단 1, 확인 필요 2, 참고 2. ...
```

읽는 법:

| 표시 | 뜻 | 누가 무엇을 하나 |
| --- | --- | --- |
| `error[syntax]` | 파일이 파싱되지 않는다 | 고친다 |
| `error[regress]` | 손대지 않은 변경 전 테스트가 실패한다 | 고친다 |
| `error[crash]` | 변경 전 테스트가 실어 온 같은 입력에서, 전에는 값을 돌려주던 함수가 예외를 낸다. 그런데 테스트는 통과한다 | 고친다 |
| `confirm[pinned]` | 변경 전 테스트가 실패하는데, 이 변경이 그 테스트도 고쳤다 | 의도한 변경이면 사람이 `evc ack <id>` |
| `confirm[integrity]` | 테스트가 삭제됐거나, assert가 줄었거나, skip이 붙었다 | 의도한 것이면 사람이 `evc ack <id>` |
| `changed` | 같은 입력에서 결과가 달라졌다. 입력과 전후 값을 보여 준다 | 읽고 의도와 맞는지 본다 |
| `unverified` | 변경한 코드를 변경 전 테스트가 실행하지 않았다 | "통과"가 아니라 "증거 없음"이다 |

핵심 규칙은 하나다. **변경 전 테스트가 기준이다.** 변경과 함께 고친 테스트, 새로 쓴 테스트는 증거로 세지 않는다. 그래서 테스트를 고쳐서 초록색으로 만드는 방법이 통하지 않는다.

이어서 해 볼 것:

```bash
evc ack 23b16ac9
```

`confirm` 항목은 사라진다. `error[crash]`의 id로 같은 명령을 주면 거절된다. 반증은 확인으로 넘길 수 없다. 확인은 그 발견의 그 내용에만 걸리고, commit을 하면 모두 풀린다.

```bash
git checkout -- tests/test_core.py && evc check
```

테스트 수정을 되돌리면 `confirm[pinned]`가 `error[regress]`로 바뀐다. 같은 실패인데, 이번에는 아무도 그 테스트를 건드리지 않았기 때문이다.

## 2. 내 프로젝트에 붙이기

대상은 git 저장소이고 pytest로 테스트하는 Python 프로젝트다. `evc`는 작업 트리를 고치지 않는다. 기준 버전과 변경 버전을 `.evc/cache/` 아래에 따로 펼쳐서 실행한다.

테스트를 돌릴 인터프리터는 `EVC_PYTHON`, 저장소의 `.venv/bin/python`, `python3` 순으로 찾는다.

### 2.1 명령줄

```bash
evc check
```

```bash
evc check --no-behavior
```

두 번째는 테스트를 실행하지 않는 검사(구문, 테스트 약화)만 한다. 1초 안에 끝난다.

`--budget 30`은 테스트 실행 한 번의 시간 한도(초)다. 넘으면 결과가 부분적이라고 표시한다. `--json`은 기계가 읽을 출력이다.

```bash
evc check --static
```

프로젝트의 코드를 실행하지 않는다. 남이 보낸 변경처럼 아직 믿지 않는 코드를 볼 때 쓴다. 컴파일 검사(gcc, javac, go vet, tsc)는 돌고, 테스트·계약·cargo는 보류하며 무엇을 보류했는지 말한다. 격리는 아니다.

```bash
evc fix
```

컴파일러가 제안한 수정(rustc, gcc)을 변경의 사본에 적용해 다시 컴파일해 보고, 확인된 것을 보여 준다. 작업 트리는 건드리지 않는다. 쓰려면:

```bash
evc fix --apply
```

**계약.** 테스트가 없는 단일 파일 프로그램(`range.c`, `Range.java`, `range.py` 등)에는 옆에 `range.c.contract.json`을 두고 commit한다.

```json
{"anchor": "n <", "description": "0 이상 10 미만인 정수만 허용한다.",
 "cases": [{"input": "9", "expected": true}, {"input": "10", "expected": false}]}
```

프로그램은 입력을 인자 하나로 받아 `true`나 `false`를 출력한다(`expected`가 문자열이면 그 글자 그대로). 다음 변경부터 `evc check`가 이 사례들을 변경 전 코드와 변경 뒤 코드에 넣어 본다. 계약은 HEAD의 것이 기준이므로, 기대값을 코드와 같이 고치면 통과가 아니라 사람의 확인을 받게 된다.

### 2.2 Claude Code에 끼워 넣기

```bash
evc init --claude
```

`.claude/settings.json`에 hook 두 개를 더한다.

| 시점 | 하는 일 | 에이전트에게 보이는 것 |
| --- | --- | --- |
| `PostToolUse` (Edit, Write 직후) | 방금 고친 파일만 본다. 구문 오류, 테스트 약화. 1초 미만 | 문제가 있으면 즉시 한 줄 |
| `Stop` (턴 종료 시도) | 전체 검사 | `error`가 있으면 턴 종료를 막고 증거를 준다. 같은 항목은 최대 3번까지 막는다. 나머지는, 그리고 3번 막고도 남은 `error`는, 사실로 한 번 전달해 최종 보고에 담기게 한다 |

에이전트가 "완료했습니다"라고 말하려는 순간에, 그 말이 맞는지를 변경 전 테스트로 확인하는 것이 요점이다.

끄려면 `.claude/settings.json`에서 `evc hook`이 들어간 항목을 지운다. hook 규격은 [Claude Code hooks 문서](https://code.claude.com/docs/en/hooks)를 따랐다.

> 미검증: hook 처리기는 hook 입력 JSON을 흉내 낸 자동 테스트로만 확인했다. 실제 Claude Code 세션 안에서 돌려 보지는 못했다. 3절의 평가 첫날에 확인할 항목이다.

### 2.3 편집기 인라인

**VS Code 확장 (권장).** VS Code, Cursor, VSCodium, code-server에서 쓴다. 확장에는 검사 로직이 없고, `evc check --json`의 결과를 화면에 옮기기만 한다.

```bash
python3 vscode/package_vsix.py
```

```bash
code --install-extension vscode/evc-0.6.1.vsix
```

![VS Code에서 본 evc](docs/img/vscode-inline.png)

| 화면 요소 | 내용 |
| --- | --- |
| 밑줄과 Problems 패널 | 발견 하나하나. hover하면 입력과 전후 값이 보이고, 운반한 테스트로 가는 링크가 붙는다 |
| 함수 위 한 줄 (CodeLens) | 고친 함수의 증거 요약. 누르면 옆 창에 상세가 열린다 |
| 줄 왼쪽 표시 | 고친 줄이 변경 전 테스트로 실행됐으면 실선, 실행되지 않았으면 점선 |
| 상태 표시줄 | 차단·확인 필요 건수. 검사 중에는 회전 표시. 누르면 전체 보고 |
| 빠른 수정 (전구) | `confirm` 항목에서 "의도한 변경으로 확인 (ack)" |

알아 둘 동작:

- **파일이 디스크에서 바뀌면 다시 검사한다.** 이 편집기에서 저장한 것이든, 터미널의 에이전트가 고친 것이든, `git checkout`이든 같다. 에이전트가 일하는 동안 편집기를 열어 두면 증거가 따라 바뀌는 것을 볼 수 있다.
- **두 번 답한다.** 테스트를 실행하지 않는 검사(구문, 테스트 약화)가 1초 안에 먼저 오고, 전체 검사가 뒤따른다.
- **새 변경이 진행 중인 검사를 끊는다.** 끊긴 검사의 테스트 프로세스도 함께 끝난다.
- **신뢰한 폴더에서만 돈다.** 저장소의 테스트를 실행하기 때문에 Restricted Mode에서는 꺼져 있다.
- **저장 전 편집 중에는** 줄 표시가 사라지고 CodeLens에 "저장 전 결과"가 붙는다.

`evc` 명령이 PATH에 없으면 설정 `evc.command`를 `python3 -m evc`나 가상환경의 경로로 바꾼다. 테스트를 돌릴 Python은 `evc.python`으로 정한다.

**확장을 쓸 수 없는 곳에서는** 확장 없이도 밑줄을 띄울 수 있다.

```bash
evc init --vscode
```

`.vscode/tasks.json`에 백그라운드 작업 `evc: watch`가 생기고, 그 출력을 problem matcher가 진단으로 바꾼다. CodeLens와 줄 표시는 없다.

**Neovim 0.11 이상** (그 밖에 임의의 language server를 받는 편집기):

```lua
vim.lsp.config('evc', { cmd = { 'evc', 'lsp' }, filetypes = { 'python' }, root_markers = { '.git' } })
vim.lsp.enable('evc')
```

> 확인 범위: 확장은 실제 VS Code 서버(1.149, 웹 빌드)에 설치해 브라우저 자동 조작으로 화면을 확인했다. 위 그림이 그 화면이다. 데스크톱 VS Code, Cursor, Neovim에서는 확인하지 못했다.

### 2.4 속도에 대해

첫 검사는 기준 버전에서 전체 테스트를 한 번(추적 포함), 관련 테스트를 한 번 더 돌린다. 그 결과는 HEAD와 변경 함수 집합별로 캐시되므로, 같은 함수를 계속 고치는 동안에는 변경 버전에서 관련 테스트만 다시 돈다. 실제 저장소에서 잰 시간은 계획서 v2의 2절에 있다.

## 3. 독립 프로젝트로 설 수 있는지 평가하기

0단계 측정은 "장치가 실제 저장소에서 돈다"까지만 말해 준다. "쓸 만한가"는 본인 작업에서 써 봐야 안다. 아래는 2주짜리 평가 절차다.

### 3.1 답해야 할 질문

1. **모르던 것을 알려 주는가.** 리뷰나 테스트로 어차피 알았을 것 말고, `evc`가 없었으면 놓쳤을 것이 있었는가.
2. **틀린 경보가 견딜 만한가.** 막지 말아야 할 때 막거나, 물을 필요 없는 것을 묻는 일이 얼마나 잦은가.
3. **흐름을 끊지 않는가.** 기다리는 시간이 작업을 방해하는가.

### 3.2 준비 (첫날, 30분)

1. 평소 쓰는 Python 프로젝트 하나에서 `evc check`가 도는지 본다. `기준 버전에서 실행된 테스트가 없다`가 나오면 `EVC_PYTHON`을 맞춘다.
2. `evc init --claude`와 `evc init --vscode` 중 실제로 쓰는 쪽을 켠다.
3. 일부러 구문 오류를 내고, 테스트 하나를 지워 보고, 함수 하나의 동작을 바꿔 본다. 2.2절과 2.3절의 "미검증" 항목이 실제로 동작하는지 여기서 확인한다. 동작하지 않으면 그것부터가 평가 결과다.

### 3.3 기록 (2주)

`evc`가 무언가를 말할 때마다 한 줄씩 적는다. 스프레드시트면 충분하다.

| 열 | 값 |
| --- | --- |
| 날짜 | |
| 표면 | hook / 편집기 / CLI |
| 종류 | syntax, regress, crash, pinned, integrity, changed, unverified |
| 판정 | **맞고 유용** (몰랐고, 행동이 바뀜) / **맞지만 이미 앎** / **틀림** (막지 말았어야 함, 물을 필요 없었음) / **무시함** |
| 대기 시간 | 체감 초 |
| 메모 | 무엇을 놓칠 뻔했나, 왜 틀렸나 |

`evc`가 조용했는데 나중에 버그가 드러난 경우도 적는다(종류: `miss`). 이것이 가장 중요한 기록이다.

자동으로 남는 것도 있다. `.evc/last.json`은 마지막 검사의 전체 보고다.

### 3.4 판정선

결과를 보기 전에 선을 정해 둔다. 숫자는 출발점이고, 시작하기 전에 본인 기준으로 고쳐도 된다. 시작한 뒤에는 고치지 않는다.

| 지표 | 계속 | 중단 또는 축소 |
| --- | --- | --- |
| "맞고 유용" 건수 | 2주에 5건 이상 | 2건 이하 |
| `error`(차단) 중 "틀림"의 비율 | 10% 이하 | 25% 이상 |
| `confirm` 중 "물을 필요 없었음"의 비율 | 50% 이하 | 80% 이상 |
| Stop hook 대기 시간의 중앙값 | 30초 이하 | 90초 이상 |
| 스스로 hook을 끈 횟수 | 0~1회 | 3회 이상 |

판정:

- **모두 "계속"**: 독립 프로젝트로 키울 근거가 있다. 다음은 계획서 v2의 "남은 일"이다.
- **"맞고 유용"은 충분한데 틀린 경보가 많다**: 차단을 끄고 보고만 하는 도구로 줄인다.
- **"맞고 유용"이 2건 이하**: 중단한다. hook 설정 몇 줄(테스트 실행)로 얻는 것과 차이가 없다는 뜻이다.

### 3.5 판단을 흐리는 것들

- 테스트가 거의 없는 프로젝트에서는 대부분 `unverified`만 나온다. 이것은 도구의 실패가 아니라 한계이고, 그 프로젝트에 쓸모가 없다는 정직한 결과다.
- 본인이 만든 도구에는 관대해진다. "맞지만 이미 앎"을 "유용"으로 올려 적지 않는다.
- 2주는 짧다. 드문 사건(삼켜진 예외)은 한 번도 안 나올 수 있다. 그 경우 그 기능의 가치는 "모름"이지 "있음"이 아니다.

## 4. microVM: 배우면서 써 보기

`evc`를 자기 저장소에 쓸 때는 격리가 필요 없다. 에이전트가 이미 그 저장소의 테스트를 직접 돌리기 때문이다. microVM은 **남의 코드**를 실행할 때 쓴다. 0단계 측정처럼 모르는 저장소 20개의 테스트를 돌리는 경우다.

### 4.1 개념

**microVM**은 Linux guest를 띄우는 데 꼭 필요한 것만 남긴 가상 머신이다. BIOS, PCI 버스, USB, 그래픽이 없고, virtio 장치 몇 개와 직렬 콘솔만 있다. 그래서 수백 밀리초 안에 부팅한다.

**Firecracker**는 그런 VM을 띄우는 프로그램(VMM)이다. 구조는 다음과 같다.

```
  호스트 커널 ── KVM ──────────────── CPU와 메모리를 하드웨어 가상화로 격리
       │
  firecracker 프로세스 (VM 하나당 하나)
       │  흉내 내는 장치: virtio-blk(디스크), virtio-net(네트워크), 직렬 콘솔
       │
  guest ── 자기 커널(vmlinux) + 자기 루트 파일시스템(ext4 이미지)
```

컨테이너와의 차이는 커널이다. 컨테이너는 호스트 커널을 함께 쓰고, microVM의 guest는 자기 커널을 쓴다. guest 안의 코드가 호스트에 닿으려면 KVM과 firecracker 프로세스의 장치 흉내 코드를 뚫어야 한다.

이 프로젝트의 VM은 한 번에 한 가지 일만 하고 사라진다.

```
  호스트                                  guest
  rootfs.ext4  읽기 전용  ───────────▶  /           Ubuntu minbase, python3, git, uv
  work.ext4    읽기·쓰기  ───────────▶  /work       clone, 가상환경, 결과 (유지됨)
  code.ext4    읽기 전용  ───────────▶  /opt/evc0   이 소스 트리 (실행 때마다 새로 만듦)
  커널 명령줄            ───────────▶  evc.cmd=…   실행할 명령 하나
  직렬 콘솔              ◀───────────  명령의 출력
```

보안 모델은 VM 두 종류의 구분이다.

| 실행 | 네트워크 카드 | 하는 일 |
| --- | --- | --- |
| `prepare` | 있음 | 저장소 clone, 의존성 내려받기 |
| `measure` | **없음** | 저장소의 코드 실행 |

코드를 실행하는 VM에는 네트워크 장치 자체가 없다. 방화벽 규칙으로 막는 것이 아니다.

### 4.2 준비

KVM이 있는 x86_64 Linux가 필요하다. 클라우드 VM 대부분과 WSL2 일부는 중첩 가상화가 꺼져 있어 `/dev/kvm`이 없다. 그 경우 4.5절의 QEMU 경로를 쓴다.

**1) KVM 확인**

```bash
[ -r /dev/kvm ] && [ -w /dev/kvm ] && echo "OK" || echo "FAIL"
```

FAIL이고 `/dev/kvm`이 존재하면 권한 문제다.

```bash
sudo setfacl -m u:${USER}:rw /dev/kvm
```

**2) Firecracker 바이너리.** [공식 getting-started](https://github.com/firecracker-microvm/firecracker/blob/main/docs/getting-started.md)의 방법이다.

```bash
ARCH="$(uname -m)"
release_url="https://github.com/firecracker-microvm/firecracker/releases"
latest=$(basename $(curl -fsSLI -o /dev/null -w  %{url_effective} ${release_url}/latest))
curl -L ${release_url}/download/${latest}/firecracker-${latest}-${ARCH}.tgz | tar -xz
sudo install -m 755 release-${latest}-${ARCH}/firecracker-${latest}-${ARCH} /usr/local/bin/firecracker
```

**3) guest 커널.** Firecracker의 CI가 쓰는 커널을 받는다.

```bash
sh microvm/get-kernel.sh
```

**4) 루트 파일시스템.** `debootstrap`과 `uv`가 필요하다(Debian/Ubuntu: `sudo apt-get install debootstrap e2fsprogs`).

```bash
sudo sh microvm/build-rootfs.sh
```

Ubuntu minbase에 python3, git을 넣고 `microvm/guest/evc-init`을 init으로 심은 뒤 `mkfs.ext4 -d`로 이미지로 만든다. 3~5분 걸린다. Debian 계열이 아니면 `ubuntu:24.04` 컨테이너를 `--privileged`로 띄워 그 안에서 실행한다.

**5) 작업 디스크**

```bash
python3 -m evc0.microvm mkwork --size 12G
```

sparse 파일이라 실제로는 쓴 만큼만 차지한다.

**6) 점검**

```bash
python3 -m evc0.microvm doctor
```

### 4.3 첫 부팅

```bash
python3 -m evc0.microvm run -- 'uname -r; cat /proc/cmdline; ip -br addr; df -h / /work'
```

볼 것:

- `uname -r`이 호스트와 다르다. guest는 자기 커널을 쓴다.
- `ip -br addr`에 `lo`만 있다. 네트워크 카드를 붙이지 않았기 때문이다.
- 마지막 줄 `[microvm] VM gone after …s`가 부팅부터 종료까지 걸린 시간이다.

안을 돌아다녀 보려면:

```bash
python3 -m evc0.microvm shell
```

`exit`을 치면 VM이 꺼진다. guest가 재부팅을 요청하면 Firecracker 프로세스가 끝나는 구조다(커널 인자 `reboot=k`).

### 4.4 측정 돌리기

`prepare`는 네트워크가 필요하므로 먼저 호스트에 TAP 장치와 NAT를 만든다.

```bash
sudo sh microvm/fc-net.sh up
```

```bash
python3 -m evc0.microvm prepare pluggy click
```

```bash
sudo sh microvm/fc-net.sh down
```

```bash
python3 -m evc0.microvm measure pluggy click
```

```bash
python3 -m evc0.microvm pull && python3 -m evc0.report
```

`pull`은 작업 디스크를 마운트하지 않고 `debugfs`로 `/results`를 읽어 낸다. root가 필요 없다.

### 4.5 KVM이 없을 때: QEMU

`qemu-system-x86_64`가 있으면 같은 커널, 같은 이미지를 QEMU의 `microvm` 머신으로 띄운다. KVM이 없으면 소프트웨어 에뮬레이션(TCG)이라 느리다. 이 저장소를 만든 환경에서는 같은 측정이 호스트의 약 25배 걸렸다(1.9초 → 52초). 배우고 확인하는 용도다.

```bash
python3 -m evc0.microvm run --backend qemu -- 'uname -r'
```

QEMU에서는 `fc-net.sh`가 필요 없다. user-mode 네트워크를 쓴다.

### 4.6 직접 해 볼 실험

배우려면 실행기를 거치지 말고 손으로 해 보는 것이 빠르다.

1. **부팅 시간.** `time python3 -m evc0.microvm run -- true`를 세 번 재고, `--vcpus 1 --mem 256`으로 바꿔 다시 잰다. 무엇이 시간을 정하는가.
2. **네트워크 없음을 확인.** `run -- 'python3 -c "import urllib.request as u; u.urlopen(\"https://example.com\", timeout=5)"'`가 어떻게 실패하는지 본다. `--net`을 주면 어떻게 달라지는가.
3. **읽기 전용 루트.** `run -- 'touch /etc/x; echo $?'`. 왜 실패하는가. `/tmp`에는 왜 쓸 수 있는가(`microvm/guest/evc-init`의 mount 줄을 본다).
4. **설정 파일을 직접 쓰기.** `evc0/microvm.py`의 `firecracker_cmd`가 만드는 JSON을 손으로 써서 `firecracker --no-api --config-file vm.json`으로 띄운다. `drives`의 순서를 바꾸면 guest의 `/dev/vdb`는 무엇이 되는가. init이 라벨(`findfs LABEL=…`)로 디스크를 찾는 이유가 여기 있다.
5. **API로 띄우기.** `--config-file` 없이 `firecracker --api-sock /tmp/fc.sock`으로 시작하고, 공식 문서대로 `curl --unix-socket`으로 `/boot-source`, `/drives/rootfs`, `/actions`를 차례로 보낸다. 설정 파일 방식과 무엇이 같은가.

### 4.7 문제 해결

| 증상 | 원인과 조치 |
| --- | --- |
| `Error: … /dev/kvm` | KVM 없음 또는 권한 없음. 4.2절 1) |
| 부팅 후 `VFS: Cannot open root device` | rootfs 이미지 경로가 틀렸거나 이미지가 깨졌다. `e2fsck -fn microvm/images/rootfs.ext4` |
| `evc-init: no work disk` | `mkwork`를 하지 않았다 |
| `prepare`에서 이름 해석 실패 | TAP/NAT가 없다. `fc-net.sh up`. DNS를 바꾸려면 `EVC0_VM_DNS` |
| guest command exit 98 | guest가 명령을 끝내기 전에 죽었다. 메모리 부족이면 `--mem 4096` |
| guest command exit 124 | `--timeout`에 걸렸다 |

> 미검증: 이 저장소를 만든 환경에는 KVM이 없었다. guest 쪽(커널 부팅, init, 디스크, 네트워크 유무, prepare, 네트워크 없는 VM 안에서의 측정, pull)은 Firecracker CI 커널을 QEMU `microvm`으로 띄워 확인했다. VM 안에서 잰 `pluggy`의 결과는 호스트에서 잰 것과 같았다. Firecracker 실행기(`firecracker_cmd`, `fc-net.sh`)는 공식 문서의 형식대로 썼지만 실행해 보지 못했다. 4.3절의 첫 부팅이 그 검증이다.

## 5. 0단계 측정 다시 하기

`results/`에 있는 수치를 직접 재현하려면 4절의 VM 안에서 돌리거나, 버려도 되는 Linux 장비에서 내장 샌드박스(전용 사용자 + 네트워크 차단, root 필요)로 돌린다.

```bash
python3 -m evc0.phase0
```

```bash
python3 -m evc0.report
```

```bash
python3 -m evc0.trial_inline click flask
```

마지막 명령은 실제 커밋을 "커밋 전 변경"으로 재현해 `evc check`를 돌린다. MVP가 남의 코드에서 얼마나 걸리고 무엇을 말하는지 본다.

## 6. 한계

- 호출 하나하나의 비교와 자원 수지는 Python과 pytest에서만 한다. Go와 TypeScript는 컴파일 검사와 테스트, 실행된 줄까지, Rust는 컴파일 검사와 테스트까지, C·C++·Java는 파일 단위 컴파일 검사와 계약까지다.
- 동작 비교는 인자와 결과의 `repr`을 비교한다. `repr`이 내용을 드러내지 않는 객체, 지연 평가 iterator, 파일·DB에 남는 효과는 보지 못한다.
- 변경 전 테스트가 실행하지 않는 코드에 대해서는 아무 말도 할 수 없다(`unverified`).
- subprocess 안에서 실행되는 코드는 추적되지 않는다.
- 중첩 함수는 이름으로 추적하지 못한다. 중첩 함수나 모듈 수준 코드가 바뀌면 전체 테스트를 돌린다.
- git이 무시하는 파일(빌드 산출물, `.env`)은 `.evc/cache`의 사본에 없다. 그런 파일이 필요한 테스트는 기준 버전에서도 실패하고, 증거에서 빠진다.
- `evc` 자체에는 격리가 없다. 자기 저장소에만 쓴다.
