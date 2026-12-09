import { AbsoluteFill } from "remotion";
import { Caption } from "./Caption";
import { leak_human } from "./output";
import { Terminal } from "./Terminal";
import { C } from "./theme";

const summary = leak_human.find((line) => line.startsWith("evc: ")) ?? "";
const lines = [...leak_human.slice(0, 5), leak_human[6], "  ⋮", summary];

export const LeakScene: React.FC = () => {
  return (
    <AbsoluteFill style={{ backgroundColor: C.bg }}>
      <Terminal
        title="shop — 사람이 실행"
        command="evc check"
        lines={lines}
        marks={[
          { find: "confirm[C0003]", color: C.yellow },
          { find: "열린 파일 0 → 1", color: C.yellow },
          { find: "^^^^^^^^^^^^^^^", color: C.yellow },
          { find: "CONFIRM", color: C.yellow },
          { find: "⋮", color: C.dim },
        ]}
      />
      <Caption text="테스트가 끝나도 닫히지 않은 파일을 찾는다" from={34} to={126} />
      <Caption text="사람에게는 ‘제한’ — 확인해야 지나간다" from={126} to={222} />
    </AbsoluteFill>
  );
};
