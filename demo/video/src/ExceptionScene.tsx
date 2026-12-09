import { AbsoluteFill } from "remotion";
import { Caption } from "./Caption";
import { exception } from "./output";
import { Terminal } from "./Terminal";
import { C } from "./theme";

const at = exception.findIndex((line) => line.startsWith("confirm[C0004]"));
const summary = exception.find((line) => line.startsWith("evc: ")) ?? "";
const lines = [
  exception[0],
  "  ⋮",
  exception[at],
  exception[at + 3],
  exception[at + 4],
  exception[at + 7],
  "  ⋮",
  summary,
];

export const ExceptionScene: React.FC = () => {
  return (
    <AbsoluteFill style={{ backgroundColor: C.bg }}>
      <Terminal
        title="shop — 예외 주석을 붙인 뒤"
        command="evc check --profile agent"
        lines={lines}
        height={516}
        top={30}
        fontSize={22}
        marks={[
          { find: "error[C0003]", color: C.red },
          { find: "confirm[C0004]", color: C.yellow },
          { find: "# evc: allow(leak) 연결을 재사용한다", color: C.accent },
          { find: "강제 단계는 가리지 못한다", color: C.red },
          { find: "FAIL", color: C.red },
          { find: "⋮", color: C.dim },
        ]}
      />
      <Caption text="예외 주석도 강제 단계는 못 가린다" from={34} to={112} />
      <Caption text="예외를 만드는 것 자체가 확인 대상" from={112} to={192} />
    </AbsoluteFill>
  );
};
