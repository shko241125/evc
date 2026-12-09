# evc 0.5.0 데모 영상

`../evc-0.5.0-demo.mp4` (30초, 1280×720, 30 fps, 한국어 자막)를 만드는 Remotion 프로젝트다.

- 화면의 터미널 내용은 `captured/*.txt`, 곧 evc 0.5.0 CLI를 실제로 돌려 받은 출력을 손대지 않고 옮긴 것이다.
  `src/output.ts`가 그 파일에서 생성되고, 장면은 그중 몇 줄을 골라 보여 준다(건너뛴 곳은 `⋮`).
- 외부 에셋이 없다. 글꼴은 시스템 글꼴만 쓰고, 이미지·음원·원격 자원을 받지 않는다.
- 장면: `Opening` → `Leak`(사람이 실행) → `Agent`(에이전트가 실행, 규칙표) → `Exception`(예외 주석) → `Fix`.

```bash
npm i
```

```bash
npx remotion studio
```

```bash
npx remotion render EvcDemo ../evc-0.5.0-demo.mp4 --crf=20
```

출력을 다시 받으려면 작은 저장소에서 `evc check`, `evc check --profile agent`, `evc rules`를 돌려
`captured/`에 저장하고 `src/output.ts`를 다시 만든다.
